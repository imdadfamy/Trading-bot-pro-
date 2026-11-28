import base64
import io
import json
import sys
import tempfile
import threading
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from trading_pro import accounts
from trading_pro.accounts import AccountService, KindMismatch, Vault, check_connection, make_dedicated_terminal
from trading_pro.server import handler_factory
from trading_pro.service import Service
from trading_pro.store import ResearchStore

PASSWORD = "Pässw0rd-très-secret-42"


class TestBackend:
    """A reversible stand-in for the Windows vault, for machines without it."""
    def protect(self, data):
        return base64.b85encode(data[::-1])

    def unprotect(self, data):
        return base64.b85decode(data)[::-1]


class FakeTerminal:
    """A MetaTrader terminal that logs in with whatever it is given and reports the account it was built for."""
    def __init__(self, *, login=555, trade_mode=0, trade_allowed=True, fail_code=None, algo=True, symbols=("XAUUSD", "EURUSD", "Volatility 10 Index")):
        self.login, self.trade_mode, self.trade_allowed, self.fail_code, self.algo = login, trade_mode, trade_allowed, fail_code, algo
        self.symbols, self.init_calls, self.calls = symbols, [], []

    def initialize(self, **options):
        self.init_calls.append(options)
        return self.fail_code is None

    def last_error(self):
        return (self.fail_code, "error")

    def shutdown(self):
        self.calls.append("shutdown")

    def account_info(self):
        return NS(login=self.login, trade_mode=self.trade_mode, trade_allowed=self.trade_allowed, currency="USD", balance=1234.5,
                  equity=1250.0, leverage=500, server="Deriv-Demo", company="Deriv (SVG) LLC")

    def terminal_info(self):
        return NS(trade_allowed=self.algo)

    def symbols_get(self):
        return [NS(name=n) for n in self.symbols]


def spec(**over):
    base_spec = {"label": "Mon compte", "kind": "demo", "login": "555", "server": "Deriv-Demo", "password": PASSWORD, "access": "trading",
                 "terminal": "C:/fake/other/terminal64.exe"}
    base_spec.update(over)
    return base_spec


class CheckTests(unittest.TestCase):
    def check(self, terminal, **over):
        options = dict(kind="demo", login=555, server="Deriv-Demo", password=PASSWORD)
        options.update(over)
        return check_connection(terminal, **options)

    def test_what_metatrader_reports_is_shown_and_the_password_goes_to_metatrader_only(self):
        terminal = FakeTerminal()
        result = self.check(terminal)
        self.assertEqual((result["kind"], result["balance"], result["currency"], result["trading_allowed"], result["algo_allowed"]),
                         ("demo", 1234.5, "USD", True, True))
        self.assertIn("XAUUSD", result["symbols_sample"])
        self.assertEqual(terminal.init_calls[0]["password"], PASSWORD)
        self.assertNotIn(PASSWORD, json.dumps(result))
        self.assertEqual(terminal.calls[-1], "shutdown")

    def test_the_declared_kind_must_be_the_detected_kind_in_both_directions(self):
        real = FakeTerminal(trade_mode=2)
        with self.assertRaises(KindMismatch) as caught:
            self.check(real, kind="demo")
        self.assertIn("RÉEL", str(caught.exception))
        self.assertEqual(real.calls[-1], "shutdown")
        with self.assertRaises(KindMismatch) as caught:
            self.check(FakeTerminal(trade_mode=0), kind="real")
        self.assertIn("DÉMO", str(caught.exception))
        with self.assertRaises(KindMismatch):
            self.check(FakeTerminal(trade_mode=1), kind="demo")                   # a contest account is neither
        self.assertEqual(self.check(FakeTerminal(trade_mode=2), kind="real")["kind"], "real")

    def test_a_refused_login_or_another_account_is_an_error_without_the_password(self):
        with self.assertRaises(RuntimeError) as caught:
            self.check(FakeTerminal(fail_code=-6))
        self.assertIn("refusé", str(caught.exception))
        self.assertNotIn(PASSWORD, str(caught.exception))
        with self.assertRaises(RuntimeError):
            self.check(FakeTerminal(login=999))                                   # connected, but to another account

    def test_the_access_declared_must_match_what_the_password_allows(self):
        investor = FakeTerminal(trade_allowed=False)
        with self.assertRaises(ValueError) as caught:
            self.check(investor, access="trading")
        self.assertIn("investisseur", str(caught.exception))
        self.assertFalse(self.check(investor, access="investor")["trading_allowed"])
        with self.assertRaises(ValueError):
            self.check(FakeTerminal(trade_allowed=True), access="investor")       # a trading password is not read-only


class VaultTests(unittest.TestCase):
    def test_a_secret_is_stored_encrypted_and_can_be_replaced_and_deleted(self):
        with tempfile.TemporaryDirectory() as temp:
            vault = Vault(Path(temp) / "vault", TestBackend())
            vault.put("account-1", PASSWORD)
            self.assertEqual(vault.get("account-1"), PASSWORD)
            raw = (Path(temp) / "vault" / "account-1.bin").read_bytes()
            self.assertNotIn(PASSWORD.encode("utf-8"), raw)
            vault.put("account-1", "autre")
            self.assertEqual(vault.get("account-1"), "autre")
            vault.delete("account-1")
            self.assertIsNone(vault.get("account-1"))
            self.assertFalse(vault.has("account-1"))
            for bad in ("../x", "a/b", "", "x" * 61):
                with self.assertRaises(ValueError):
                    vault.put(bad, "x")
            with self.assertRaises(ValueError):
                vault.put("ok", "")

    @unittest.skipUnless(sys.platform == "win32", "the Windows vault")
    def test_the_windows_vault_round_trips_and_writes_no_plaintext(self):
        with tempfile.TemporaryDirectory() as temp:
            vault = Vault(Path(temp))
            vault.put("acc", PASSWORD)
            self.assertEqual(vault.get("acc"), PASSWORD)
            raw = (Path(temp) / "acc.bin").read_bytes()
            self.assertNotIn(PASSWORD.encode("utf-8"), raw)
            self.assertNotIn("Pässw0rd".encode("utf-16-le"), raw)


class ServiceBase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.store = ResearchStore(str(root / "t.db"))
        self.terminal = FakeTerminal()
        self.lock = threading.Lock()
        self.source = root / "MetaTrader 5"
        (self.source / "Bases" / "Deriv").mkdir(parents=True)
        (self.source / "Bases" / "Deriv" / "history.dat").write_text("x" * 100)
        (self.source / "terminal64.exe").write_text("exe")
        (self.source / "Config").mkdir()
        (self.source / "Config" / "common.ini").write_text("[Common]")
        self.service = AccountService(self.store, root / "vault", root / "terminals", module=lambda: self.terminal, lock=self.lock,
                                      primary_terminal=str(self.source / "terminal64.exe"), backend=TestBackend())
        patcher = mock.patch.object(accounts, "find_terminals", return_value=[
            {"path": str(self.source / "terminal64.exe"), "label": "MetaTrader 5"}, {"path": "C:/fake/other/terminal64.exe", "label": "Other"}])
        patcher.start()
        self.addCleanup(patcher.stop)

    def all_text(self):
        events = json.dumps(self.store.journal.events(200), default=str)
        with self.store.journal.connect() as db:
            rows = json.dumps([dict(r) for r in db.execute("SELECT * FROM accounts")], default=str)
        return events + rows


class RegistryTests(ServiceBase):
    def test_a_demo_account_is_connected_checked_and_listed_without_its_password(self):
        account = self.service.create(spec(), "t")
        self.assertEqual((account["label"], account["kind"], account["login"], account["access"], account["active"], account["has_password"]),
                         ("Mon compte", "demo", 555, "trading", False, True))
        self.assertEqual(account["last_check"]["balance"], 1234.5)
        self.assertNotIn(PASSWORD, self.all_text())                              # not in the database, nor in the journal
        self.assertNotIn(PASSWORD, json.dumps(self.service.list()))
        self.assertEqual(self.service.vault.get(f"account-{account['id']}"), PASSWORD)
        listing = self.service.list()
        self.assertEqual([a["label"] for a in listing["accounts"]], ["Mon compte"])
        self.assertIn("account.connected", [e["kind"] for e in self.store.journal.events(10)])

    def test_a_real_account_is_refused_when_the_broker_says_it_is_a_demo_and_nothing_is_left_behind(self):
        with self.assertRaises(KindMismatch):
            self.service.create(spec(kind="real"), "t")
        self.assertEqual(self.service.list()["accounts"], [])
        self.assertEqual(list((Path(self.folder.name) / "vault").glob("*")) if (Path(self.folder.name) / "vault").exists() else [], [])
        self.terminal.trade_mode = 2                                              # the same account, really a real one
        account = self.service.create(spec(kind="real", label="Réel"), "t")
        self.assertEqual((account["kind"], account["active"]), ("real", False))   # never active on its own
        with self.assertRaises(KindMismatch):
            self.service.create(spec(kind="demo", label="Faux démo"), "t")

    def test_a_private_copy_of_metatrader_is_made_without_its_history_and_removed_when_the_connection_fails(self):
        account = self.service.create(spec(terminal="dedicated"), "t")
        copy = Path(self.folder.name) / "terminals" / account["id"]
        self.assertTrue((copy / "terminal64.exe").is_file())
        self.assertTrue((copy / "Config" / "common.ini").is_file())
        self.assertFalse((copy / "Bases").exists())                               # the downloaded history is not copied
        self.assertTrue(account["dedicated_terminal"])
        options = self.terminal.init_calls[-1]
        self.assertEqual((Path(options["path"]), options["portable"]), (copy / "terminal64.exe", True))
        failing = FakeTerminal(fail_code=-6)
        self.service._module = lambda: failing
        before = set(p.name for p in (Path(self.folder.name) / "terminals").iterdir())
        with self.assertRaises(RuntimeError):
            self.service.create(spec(terminal="dedicated", label="Raté"), "t")
        self.assertEqual(set(p.name for p in (Path(self.folder.name) / "terminals").iterdir()), before)   # no half-made copy
        self.assertEqual(len(self.service.list()["accounts"]), 1)

    def test_the_primary_metatrader_cannot_be_borrowed_and_unknown_ones_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.service.create(spec(terminal=str(self.source / "terminal64.exe")), "t")
        self.assertIn("compte principal", str(caught.exception))
        with self.assertRaises(ValueError):
            self.service.create(spec(terminal="C:/anything/else.exe"), "t")
        self.assertEqual(self.service.create(spec(), "t")["terminal"], "other")

    def test_the_form_is_validated(self):
        for bad in ({"label": ""}, {"label": "x" * 61}, {"kind": "paper"}, {"access": "root"}, {"login": "abc"}, {"login": "0"},
                    {"server": ""}, {"password": ""}, {"password": None}):
            with self.assertRaises(ValueError, msg=str(bad)):
                self.service.create(spec(**bad), "t")
        with self.assertRaises(ValueError):
            self.service.create("not a form", "t")

    def test_the_pilots_lock_is_held_while_metatrader_is_used(self):
        held = []
        real_check = accounts.check_connection

        def watching(*args, **kwargs):
            held.append(self.lock.locked())
            return real_check(*args, **kwargs)
        with mock.patch.object(accounts, "check_connection", watching):
            self.service.create(spec(), "t")
        self.assertEqual(held, [True])

    def test_an_account_can_be_renamed_activated_rechecked_re_passworded_and_deleted(self):
        account = self.service.create(spec(terminal="dedicated"), "t")
        ident = account["id"]
        self.assertEqual(self.service.update(ident, {"label": "Renommé"}, "t")["label"], "Renommé")
        self.assertTrue(self.service.update(ident, {"active": True}, "t")["active"])
        self.assertFalse(self.service.update(ident, {"active": False}, "t")["active"])
        self.terminal.balance_marker = True
        self.assertEqual(self.service.recheck(ident, "t")["last_check"]["login"], 555)
        self.service.update(ident, {"password": "nouveau-mot-de-passe"}, "t")
        self.assertEqual(self.service.vault.get(f"account-{ident}"), "nouveau-mot-de-passe")
        self.assertEqual(self.terminal.init_calls[-1]["password"], "nouveau-mot-de-passe")   # the new password was tested first
        self.assertNotIn("nouveau-mot-de-passe", self.all_text())
        self.service._module = lambda: FakeTerminal(fail_code=-6)
        with self.assertRaises(RuntimeError):
            self.service.update(ident, {"password": "mauvais"}, "t")                     # a wrong one is not saved
        self.assertEqual(self.service.vault.get(f"account-{ident}"), "nouveau-mot-de-passe")
        with self.assertRaises(ValueError):
            self.service.update(ident, {}, "t")
        with self.assertRaises(ValueError):
            self.service.update(ident, {"active": "yes"}, "t")
        copy = Path(self.folder.name) / "terminals" / ident
        self.assertTrue(copy.exists())
        self.service.delete(ident, "t")
        self.assertFalse(copy.exists())
        self.assertFalse(self.service.vault.has(f"account-{ident}"))
        self.assertEqual(self.service.list()["accounts"], [])
        with self.assertRaises(ValueError):
            self.service.get(ident)

    def test_a_read_only_account_can_never_be_active(self):
        self.terminal.trade_allowed = False
        account = self.service.create(spec(access="investor"), "t")
        self.assertEqual(account["access"], "investor")
        with self.assertRaises(ValueError) as caught:
            self.service.update(account["id"], {"active": True}, "t")
        self.assertIn("lecture seule", str(caught.exception))

    def test_the_primary_account_comes_from_the_environment_and_is_protected(self):
        self.service.ensure_primary(login=777, server="Deriv-Demo", terminal_path="C:/x/terminal64.exe")
        self.service.ensure_primary(login=888, server="Other", terminal_path="")        # once only
        primary = self.service.list()["accounts"][0]
        self.assertEqual((primary["id"], primary["login"], primary["primary"], primary["active"], primary["kind"]),
                         ("principal", 777, True, True, "demo"))
        self.assertTrue(primary["has_password"])
        with self.assertRaises(ValueError):
            self.service.delete("principal", "t")
        with self.assertRaises(ValueError):
            self.service.update("principal", {"password": "x"}, "t")
        with self.assertRaises(ValueError):
            self.service.recheck("principal", "t")
        self.service.ensure_primary(login=None, server=None, terminal_path=None)         # nothing configured: nothing happens

    def test_a_connection_can_be_tested_without_saving_anything(self):
        result = self.service.test(spec())
        self.assertEqual(result["kind"], "demo")
        self.assertEqual(self.service.list()["accounts"], [])
        with self.assertRaises(ValueError):
            self.service.test(spec(terminal="dedicated"))                                 # the private copy is made when saving


class HttpTests(ServiceBase):
    def call(self, method, path, body=None, key=None):
        service = Service(str(Path(self.folder.name) / "http.db"))
        service.accounts = AccountService(service.store, Path(self.folder.name) / "v2", Path(self.folder.name) / "t2",
                                          module=lambda: self.terminal, primary_terminal=str(self.source / "terminal64.exe"), backend=TestBackend())
        self.http_service = getattr(self, "http_service", None) or service
        service = self.http_service
        cls = handler_factory(service, "secret-key", None)
        data = json.dumps(body).encode() if body is not None else b""
        handler = cls.__new__(cls)
        headers = Message()
        headers["Content-Length"] = str(len(data))
        if key:
            headers["X-Operator-Key"] = key
        handler.wfile, handler.rfile = io.BytesIO(), io.BytesIO(data)
        handler.request_version, handler.requestline = "HTTP/1.1", f"{method} {path} HTTP/1.1"
        handler.command, handler.path, handler.headers = method, path, headers
        getattr(handler, f"do_{method}")()
        head, payload = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(head.split()[1]), payload.decode("utf-8")

    def test_every_account_route_needs_the_operator_key_and_no_response_holds_the_password(self):
        for method, path in (("GET", "/accounts"), ("POST", "/accounts"), ("POST", "/accounts/test"), ("POST", "/accounts/update"),
                             ("POST", "/accounts/recheck"), ("POST", "/accounts/delete")):
            self.assertEqual(self.call(method, path, {} if method == "POST" else None)[0], 403, path)
        code, text = self.call("POST", "/accounts", spec(), key="secret-key")
        self.assertEqual(code, 201)
        self.assertNotIn(PASSWORD, text)
        ident = json.loads(text)["account"]["id"]
        code, text = self.call("GET", "/accounts", key="secret-key")
        self.assertEqual((code, json.loads(text)["accounts"][0]["id"]), (200, ident))
        self.assertNotIn(PASSWORD, text)
        code, text = self.call("POST", "/accounts/test", spec(), key="secret-key")
        self.assertEqual((code, json.loads(text)["check"]["kind"]), (200, "demo"))
        self.assertNotIn(PASSWORD, text)
        code, text = self.call("POST", "/accounts/update", {"id": ident, "patch": {"active": True}}, key="secret-key")
        self.assertEqual((code, json.loads(text)["account"]["active"]), (200, True))
        code, text = self.call("POST", "/accounts", spec(kind="real"), key="secret-key")        # the account is a demo: refused
        self.assertEqual(code, 400)
        self.assertIn("DÉMO", text)
        self.assertNotIn(PASSWORD, text)
        self.terminal.fail_code = -6
        code, text = self.call("POST", "/accounts", spec(label="Autre"), key="secret-key")
        self.assertEqual(code, 409)
        self.assertNotIn(PASSWORD, text)
        self.assertEqual(self.call("POST", "/accounts/delete", {"id": ident}, key="secret-key")[0], 200)
        self.assertEqual(self.call("POST", "/accounts/delete", {"id": ident}, key="secret-key")[0], 400)   # already gone


class CopyTests(unittest.TestCase):
    def test_a_private_copy_refuses_a_missing_source_and_an_existing_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                make_dedicated_terminal(Path(temp) / "nope" / "terminal64.exe", Path(temp) / "copy")
            source = Path(temp) / "src"
            source.mkdir()
            (source / "terminal64.exe").write_text("x")
            make_dedicated_terminal(source / "terminal64.exe", Path(temp) / "copy")
            with self.assertRaises(ValueError):
                make_dedicated_terminal(source / "terminal64.exe", Path(temp) / "copy")


if __name__ == "__main__":
    unittest.main()

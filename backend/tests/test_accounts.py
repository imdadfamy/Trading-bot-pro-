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


class PrivateCopyStartTests(ServiceBase):
    """A new private copy of MetaTrader needs about a minute for its first start: it is started and waited for BEFORE the connection check,
    closed and removed when the connection fails, and a copy left behind by an older failed attempt is cleaned up."""

    def setUp(self):
        super().setUp()
        root = Path(self.folder.name)
        self.started, self.stopped = [], []

        def launcher(exe):
            self.started.append(Path(exe))
            logs = Path(exe).parent / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            line = "CI 0 12:33:38 Compiler " + accounts.FIRST_START_DONE
            (logs / "20261130.log").write_bytes(("KS 0 12:33:16 Terminal started\n" + line).encode("utf-16"))
        self.service = AccountService(self.store, root / "vault", root / "terminals", module=lambda: self.terminal, lock=self.lock,
                                      primary_terminal=str(self.source / "terminal64.exe"), backend=TestBackend(),
                                      launcher=launcher, stopper=lambda exe: self.stopped.append(Path(exe)), first_start_seconds=3.0,
                                      orphan_age_seconds=0.0)
        pause = mock.patch.object(accounts, "READY_PAUSE", 0.0)
        pause.start()
        self.addCleanup(pause.stop)

    def test_the_copy_is_started_and_waited_for_before_the_connection_is_checked(self):
        order = []
        original = self.terminal.initialize
        self.terminal.initialize = lambda **o: (order.append(("check", bool(self.started))), original(**o))[1]
        account = self.service.create(spec(terminal="dedicated"), "t")
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.terminal.init_calls[-1]["timeout"], 60000)             # a copy that has never connected has to find the servers first
        self.assertEqual(self.started[0].parent.name, account["id"])
        self.assertEqual(order, [("check", True)])                                   # the connection was tried after the copy was started
        self.assertEqual(self.stopped, [])                                           # and the copy stays open: the account uses it

    def test_a_failed_connection_closes_the_copy_and_removes_its_folder(self):
        self.terminal.fail_code = -6
        with self.assertRaises(RuntimeError):
            self.service.create(spec(terminal="dedicated"), "t")
        self.assertEqual(len(self.stopped), 1)                                       # its MetaTrader window was closed
        self.assertEqual(self.stopped[0].name, "terminal64.exe")
        self.assertEqual(list((Path(self.folder.name) / "terminals").glob("*")), [])
        self.assertEqual(self.service.list()["accounts"], [])

    def test_a_copy_that_never_finishes_starting_is_still_tried_and_then_cleaned_up_when_it_does_not_answer(self):
        self.service._launcher = lambda exe: self.started.append(Path(exe))          # no log: the first start never ends
        self.terminal.fail_code = -10005
        with mock.patch.object(accounts.time, "sleep", lambda s: None):
            with self.assertRaises(RuntimeError) as ctx:
                self.service.create(spec(terminal="dedicated"), "t")
        self.assertIn("réessaie", str(ctx.exception))                                 # the message says what to do
        self.assertEqual(len(self.stopped), 1)

    def test_a_copy_left_behind_by_an_older_failed_attempt_is_closed_and_deleted_but_a_registered_one_is_kept(self):
        kept = self.service.create(spec(terminal="dedicated", label="Gardé"), "t")
        orphan = Path(self.folder.name) / "terminals" / "oldattempt01"
        (orphan / "logs").mkdir(parents=True)
        (orphan / "terminal64.exe").write_text("exe")
        self.terminal.login = 556
        self.service.create(spec(terminal="dedicated", label="Nouveau", login="556"), "t")
        self.assertFalse(orphan.exists())
        self.assertIn(orphan / "terminal64.exe", self.stopped)
        self.assertTrue((Path(self.folder.name) / "terminals" / kept["id"]).exists())
        self.assertIn("account.orphan_removed", [e["kind"] for e in self.store.journal.events(30)])

    def test_waiting_for_the_first_start_gives_up_after_the_delay_and_stops_as_soon_as_it_is_done(self):
        ticks = iter(range(1000))
        copy = Path(self.folder.name) / "waiting" / "terminal64.exe"
        copy.parent.mkdir(parents=True)
        self.assertFalse(accounts.wait_first_start(copy, seconds=5, poll=1, sleep=lambda s: None, clock=lambda: next(ticks)))
        (copy.parent / "logs").mkdir()
        (copy.parent / "logs" / "a.log").write_bytes(accounts.FIRST_START_DONE.encode("utf-16"))
        self.assertTrue(accounts.wait_first_start(copy, seconds=5, poll=1, sleep=lambda s: None, clock=lambda: 0))

    def test_deleting_an_account_closes_its_copy_too(self):
        account = self.service.create(spec(terminal="dedicated"), "t")
        self.service.delete(account["id"], "t")
        self.assertEqual(len(self.stopped), 1)
        self.assertFalse((Path(self.folder.name) / "terminals" / account["id"]).exists())


class MainAccountTests(ServiceBase):
    """The account the pilot works through is a choice of the registry: its login, its password from the vault, its MetaTrader."""

    def setUp(self):
        super().setUp()
        self.service.ensure_primary(login=999, server="Deriv-Demo", terminal_path=str(self.source / "terminal64.exe"))
        self.terminal.login = 555
        self.account = self.service.create(spec(terminal="dedicated"), "t")

    def test_until_an_account_is_chosen_the_pilot_keeps_reading_env_local_and_the_registry_shows_that_account_as_main(self):
        self.assertIsNone(self.service.main_connection())                                   # nothing to connect with: .env.local is read
        mains = [a["id"] for a in self.service.list()["accounts"] if a["primary"]]
        self.assertEqual(mains, ["principal"])

    def test_choosing_an_account_as_main_retires_the_env_one_and_gives_the_pilot_its_own_connection(self):
        view = self.service.set_main(self.account["id"], "t")
        self.assertTrue(view["primary"] and view["active"])
        listing = self.service.list()["accounts"]
        self.assertEqual([a["id"] for a in listing], [self.account["id"]])                  # the .env.local entry is gone
        self.assertEqual([a["id"] for a in listing if a["primary"]], [self.account["id"]])
        connection = self.service.main_connection()
        self.assertEqual((connection["login"], connection["server"], connection["password"], connection["portable"]),
                         (555, "Deriv-Demo", PASSWORD, True))
        self.assertEqual(Path(connection["terminal_path"]).parent.name, self.account["id"])  # through ITS copy of MetaTrader, not the main install
        self.service.ensure_primary(login=999, server="Deriv-Demo", terminal_path=str(self.source / "terminal64.exe"))
        self.assertEqual([a["id"] for a in self.service.list()["accounts"]], [self.account["id"]])   # a restart does not bring .env.local back
        self.assertIn("account.main_changed", [e["kind"] for e in self.store.journal.events(20)])
        self.assertNotIn(PASSWORD, self.all_text())

    def test_only_a_demo_trading_account_with_its_password_can_be_the_main_one(self):
        self.terminal.login, self.terminal.trade_mode = 556, 2
        real = self.service.create(spec(kind="real", login="556", label="Réel"), "t")
        with self.assertRaises(ValueError):
            self.service.set_main(real["id"], "t")
        self.service.vault.delete(f"account-{self.account['id']}")
        with self.assertRaises(ValueError):
            self.service.set_main(self.account["id"], "t")                                   # its password is gone
        with self.assertRaises(ValueError):
            self.service.set_main("nope", "t")
        self.assertEqual([a["id"] for a in self.service.list()["accounts"] if a["primary"]], ["principal"])   # nothing changed

    def test_the_main_account_is_not_run_as_an_extra_account_and_cannot_be_switched_off_or_deleted(self):
        self.service.update(self.account["id"], {"active": True}, "t")
        self.assertEqual([r["account_id"] for r in self.service.runnable()], [self.account["id"]])
        self.service.set_main(self.account["id"], "t")
        self.assertEqual(self.service.runnable(), [])                                        # the pilot runs it itself
        with self.assertRaises(ValueError):
            self.service.systems(self.account["id"])                                          # its settings are the application's
        with self.assertRaises(ValueError):
            self.service.update(self.account["id"], {"active": False}, "t")
        with self.assertRaises(ValueError) as ctx:
            self.service.delete(self.account["id"], "t")
        self.assertIn("compte principal", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.service.set_main(self.account["id"], "t")                                    # already main
        self.assertTrue(self.service.update(self.account["id"], {"label": "Mon principal"}, "t")["primary"])   # but it can be renamed

    def test_the_pilot_is_built_from_the_main_account_of_the_registry(self):
        from trading_pro import autopilot_runtime
        self.service.set_main(self.account["id"], "t")
        executor = autopilot_runtime.mt5_executor(module=self.terminal, account=self.service.main_connection())
        self.assertEqual((executor.login, executor.server, executor.password, executor.portable), (555, "Deriv-Demo", PASSWORD, True))
        self.assertEqual(Path(executor.terminal_path).parent.name, self.account["id"])
        legacy = autopilot_runtime.mt5_executor(module=self.terminal, environ={"TIP_MT5_DEMO_LOGIN": "999", "TIP_MT5_DEMO_SERVER": "Deriv-Demo"})
        self.assertEqual((legacy.login, legacy.portable), (999, False))                      # without a main account: .env.local, as before


class DuplicateAccountTests(ServiceBase):
    def test_the_same_broker_account_cannot_be_connected_twice_not_even_the_main_one(self):
        self.service.ensure_primary(login=555, server="Deriv-Demo", terminal_path=str(self.source / "terminal64.exe"))
        with self.assertRaises(ValueError) as ctx:
            self.service.create(spec(), "t")                                          # login 555 on Deriv-Demo is the main account's
        self.assertIn("déjà connecté", str(ctx.exception))
        self.assertIn("AUTRE compte", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.service.test(spec(server="deriv-demo"))                              # the server name is compared without case
        self.assertEqual([a["id"] for a in self.service.list()["accounts"]], ["principal"])
        self.terminal.login = 556
        other = self.service.create(spec(login="556", label="Autre"), "t")            # another login is fine
        self.assertEqual(other["login"], 556)
        with self.assertRaises(ValueError):
            self.service.create(spec(login="556", label="Encore"), "t")
        self.terminal.login = 557
        elsewhere = self.service.create(spec(login="557", server="Autre-Serveur", label="Ailleurs"), "t")
        self.assertEqual(elsewhere["login"], 557)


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
        self.terminal.login = 556
        with self.assertRaises(KindMismatch):
            self.service.create(spec(kind="demo", label="Faux démo", login="556"), "t")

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
            self.service.create(spec(terminal="dedicated", label="Raté", login="556"), "t")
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
        code, text = self.call("POST", "/accounts/test", spec(), key="secret-key")           # tested before it is saved
        self.assertEqual((code, json.loads(text)["check"]["kind"]), (200, "demo"))
        self.assertNotIn(PASSWORD, text)
        code, text = self.call("POST", "/accounts", spec(), key="secret-key")
        self.assertEqual(code, 201)
        self.assertNotIn(PASSWORD, text)
        ident = json.loads(text)["account"]["id"]
        code, text = self.call("GET", "/accounts", key="secret-key")
        self.assertEqual((code, json.loads(text)["accounts"][0]["id"]), (200, ident))
        self.assertNotIn(PASSWORD, text)
        code, text = self.call("POST", "/accounts/update", {"id": ident, "patch": {"active": True}}, key="secret-key")
        self.assertEqual((code, json.loads(text)["account"]["active"]), (200, True))
        self.terminal.login = 556                                                              # another account, which is a demo too
        code, text = self.call("POST", "/accounts", spec(kind="real", login="556"), key="secret-key")        # announced real: refused
        self.assertEqual(code, 400)
        self.assertIn("DÉMO", text)
        self.assertNotIn(PASSWORD, text)
        self.terminal.fail_code = -6
        code, text = self.call("POST", "/accounts", spec(label="Autre", login="558"), key="secret-key")   # a new account whose connection is refused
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

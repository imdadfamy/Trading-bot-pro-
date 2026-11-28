"""Trading accounts: a registry, a protected password vault, and a connection check that never trusts what the user declared.

A person connects an account by giving a label, the login, the server and the password; the application tests the connection
and shows what MetaTrader really reports (demo or real, balance, whether trading is allowed). The declared kind must match the
detected one. Passwords are encrypted with the Windows user's own key (DPAPI) in files of their own, and never appear in the
database, the journal, a response or an error message. The registry only records accounts: sending orders on them is a
separate, later step; the primary account (from ``.env.local``) keeps working exactly as before.
"""
from __future__ import annotations

import ctypes
import json
import re
import shutil
import sys
import uuid
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path

from .mt5_status import DEFAULT_PATTERNS, DEFAULT_TERMINAL, ReadOnlyMT5

KINDS = ("demo", "real")
ACCESS = ("trading", "investor")
ENTROPY = b"trading-intelligence-pro:account-password"
LOGIN_ERRORS = {-6: "identifiant, mot de passe ou serveur refusé par le courtier", -10005: "délai dépassé : le serveur ne répond pas",
                -10003: "MetaTrader introuvable à cet emplacement", -10004: "MetaTrader ne démarre pas", -2: "paramètres de connexion invalides",
                -5: "connexion impossible : MetaTrader n'a pas répondu"}
COPY_IGNORE = shutil.ignore_patterns("Bases", "Logs", "Tester", "*.log", "uninstall.exe", "Profiles", "Sounds")


class KindMismatch(ValueError):
    """The account is not of the kind the user declared."""


# ---------------------------------------------------------------- the protected vault
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


class DpapiBackend:
    """Windows Data Protection API: only the same Windows user, on the same machine, can decrypt."""

    def _call(self, function: str, data: bytes) -> bytes:
        if sys.platform != "win32":
            raise RuntimeError("Secure password storage needs Windows")
        source = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
        entropy = _Blob(len(ENTROPY), ctypes.cast(ctypes.create_string_buffer(ENTROPY, len(ENTROPY)), ctypes.POINTER(ctypes.c_char)))
        out = _Blob()
        crypt = ctypes.windll.crypt32
        call = getattr(crypt, function)
        if function == "CryptProtectData":
            ok = call(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0, ctypes.byref(out))
        else:
            ok = call(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0, ctypes.byref(out))
        if not ok:
            raise RuntimeError("Windows could not protect or unprotect the password")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)

    def protect(self, data: bytes) -> bytes:
        return self._call("CryptProtectData", data)

    def unprotect(self, data: bytes) -> bytes:
        return self._call("CryptUnprotectData", data)


class Vault:
    """One encrypted file per secret. Nothing readable is ever written."""

    def __init__(self, folder: Path, backend=None):
        self.folder = Path(folder)
        self.backend = backend or DpapiBackend()

    def _path(self, ref: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", ref):
            raise ValueError("Invalid secret reference")
        return self.folder / f"{ref}.bin"

    def put(self, ref: str, secret: str) -> None:
        if not isinstance(secret, str) or not secret or "\x00" in secret or len(secret) > 200:
            raise ValueError("Invalid password")
        self.folder.mkdir(parents=True, exist_ok=True)
        self._path(ref).write_bytes(self.backend.protect(secret.encode("utf-8")))

    def get(self, ref: str) -> str | None:
        path = self._path(ref)
        return self.backend.unprotect(path.read_bytes()).decode("utf-8") if path.is_file() else None

    def has(self, ref: str) -> bool:
        return self._path(ref).is_file()

    def delete(self, ref: str) -> None:
        path = self._path(ref)
        if path.is_file():
            path.unlink()


# ---------------------------------------------------------------- terminals on this computer
def find_terminals(extra_roots=()) -> list[dict]:
    """The MetaTrader terminals installed on this computer (a folder holding terminal64.exe)."""
    roots = [Path(r"C:\Program Files"), Path(r"C:\Program Files (x86)"), *map(Path, extra_roots)]
    found = []
    for root in roots:
        try:
            for folder in sorted(root.iterdir()):
                exe = folder / "terminal64.exe"
                if exe.is_file():
                    found.append({"path": str(exe), "label": folder.name})
        except OSError:
            continue
    return found


def make_dedicated_terminal(source_exe: Path, destination: Path) -> Path:
    """A private copy of a MetaTrader program (without its downloaded history), so that one account has its own window."""
    source = Path(source_exe)
    if not source.is_file():
        raise ValueError("MetaTrader source introuvable")
    if destination.exists():
        raise ValueError("Ce dossier existe déjà")
    shutil.copytree(source.parent, destination, ignore=COPY_IGNORE)
    return destination / source.name


# ---------------------------------------------------------------- the connection check
def check_connection(module, *, kind: str, login: int, server: str, password: str, terminal_path: str | None = None,
                     portable: bool = False, access: str = "trading", timeout_ms: int = 20000) -> dict:
    """Connect once with the given credentials and report what MetaTrader really says. Raises with a safe message.

    The password goes to MetaTrader only. The declared kind must equal the detected kind and the declared access must
    match what the password allows; anything else is refused.
    """
    mt5 = ReadOnlyMT5(module)
    options = {"timeout": timeout_ms, "login": login, "password": password, "server": server}
    if terminal_path:
        options["path"] = terminal_path
    if portable:
        options["portable"] = True
    if not mt5.initialize(**options):
        code = mt5.last_error()[0]
        mt5.shutdown()
        raise RuntimeError("Connexion refusée : " + LOGIN_ERRORS.get(code, f"erreur MetaTrader {code}"))
    try:
        account = mt5.account_info()
        if account is None or getattr(account, "login", None) != login:
            raise RuntimeError("Connexion refusée : MetaTrader n'est pas connecté à ce compte")
        detected = {0: "demo", 2: "real"}.get(getattr(account, "trade_mode", None), "contest")
        if detected != kind:
            words = {"demo": "DÉMO", "real": "RÉEL", "contest": "CONCOURS"}
            raise KindMismatch(f"Ce compte est {words[detected]} chez le courtier, "
                               f"pas {'RÉEL' if kind == 'real' else 'DÉMO'} comme tu l'as indiqué : rien n'a été enregistré.")
        trading_allowed = bool(getattr(account, "trade_allowed", False))
        if access == "investor" and trading_allowed:
            raise ValueError("Ce mot de passe permet de trader : pour une lecture seule, utilise le mot de passe investisseur.")
        if access == "trading" and not trading_allowed:
            raise ValueError("Ce mot de passe ne permet pas de trader (mot de passe investisseur, ou trading désactivé par le courtier). "
                             "Choisis « lecture seule » ou entre le mot de passe principal.")
        terminal = mt5.terminal_info()
        symbols = mt5.symbols_get() or ()
        names = [s.name for s in symbols]
        return {"login": login, "server": getattr(account, "server", server), "company": getattr(account, "company", ""),
                "currency": getattr(account, "currency", ""), "balance": round(float(getattr(account, "balance", 0)), 2),
                "equity": round(float(getattr(account, "equity", 0)), 2), "leverage": getattr(account, "leverage", None),
                "kind": detected, "trading_allowed": trading_allowed, "algo_allowed": bool(getattr(terminal, "trade_allowed", False)),
                "symbols_total": len(names), "symbols_sample": _sample(names),
                "checked_at": datetime.now(timezone.utc).isoformat()}
    finally:
        mt5.shutdown()


def _sample(names: list[str], limit: int = 12) -> list[str]:
    import fnmatch
    picked = [n for n in names if any(fnmatch.fnmatch(n.lower(), p.lower()) for p in DEFAULT_PATTERNS)]
    return picked[:limit]


# ---------------------------------------------------------------- the registry
class AccountService:
    def __init__(self, store, vault_dir: Path, terminals_dir: Path, *, module=None, lock=None, primary_terminal: str | None = None,
                 backend=None):
        self.store, self.terminals_dir, self.lock = store, Path(terminals_dir), lock
        self.vault = Vault(vault_dir, backend)
        self._module = module
        self.primary_terminal = primary_terminal or (str(DEFAULT_TERMINAL) if Path(DEFAULT_TERMINAL).is_file() else None)

    # -- helpers
    def _mt5(self):
        if self._module is not None:
            return self._module() if callable(self._module) else self._module
        try:
            import MetaTrader5  # type: ignore
        except ImportError as exc:
            raise RuntimeError("Le module MetaTrader5 n'est pas installé") from exc
        return MetaTrader5

    @staticmethod
    def _rows(store, query, args=()):
        with store.journal.connect() as db:
            return [dict(r) for r in db.execute(query, args)]

    def _public(self, row: dict) -> dict:
        check = json.loads(row.get("last_check") or "null")
        path = row.get("terminal_path") or ""
        return {"id": row["account_id"], "label": row["label"], "kind": row["kind"], "login": row["login"], "server": row["server"],
                "access": row["access"], "active": bool(row["active"]), "primary": row["secret_source"] == "env",
                "has_password": row["secret_source"] == "env" or self.vault.has(f"account-{row['account_id']}"),
                "terminal": Path(path).parent.name if path else "", "dedicated_terminal": bool(row["dedicated"]),
                "created_at": row["created_at"], "last_check": check}

    def list(self) -> dict:
        rows = self._rows(self.store, "SELECT * FROM accounts ORDER BY created_at")
        return {"accounts": [self._public(r) for r in rows], "terminals": find_terminals(),
                "reading_guide": "Un compte réel ne peut être connecté qu'avec un type vérifié : le type annoncé doit être celui que MetaTrader détecte."}

    def get(self, account_id: str) -> dict:
        rows = self._rows(self.store, "SELECT * FROM accounts WHERE account_id=?", (account_id,))
        if not rows:
            raise ValueError("Compte inconnu")
        return rows[0]

    def ensure_primary(self, *, login: int | None, server: str | None, terminal_path: str | None) -> None:
        """The account configured in .env.local becomes the first entry, unchanged: its password stays where it is."""
        if not login or not server or self._rows(self.store, "SELECT 1 FROM accounts WHERE secret_source='env'"):
            return
        with self.store.journal.connect() as db:
            db.execute("INSERT INTO accounts(account_id,label,kind,login,server,access,terminal_path,secret_source,active,dedicated,created_at,last_check) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("principal", "Compte démo principal", "demo", int(login), server, "trading", terminal_path or "", "env", 1, 0,
                        datetime.now(timezone.utc).isoformat(), None))

    # -- validation of what the form sends
    @staticmethod
    def _spec(spec: dict) -> dict:
        if not isinstance(spec, dict):
            raise ValueError("Formulaire invalide")
        label = str(spec.get("label", "")).strip()
        kind, access = spec.get("kind"), spec.get("access") or "trading"
        server, password = str(spec.get("server", "")).strip(), spec.get("password")
        try:
            login = int(str(spec.get("login", "")).strip())
        except ValueError as exc:
            raise ValueError("L'identifiant doit être un nombre") from exc
        if not 1 <= len(label) <= 60:
            raise ValueError("Donne un nom au compte (60 caractères au plus)")
        if kind not in KINDS or access not in ACCESS:
            raise ValueError("Type de compte ou d'accès invalide")
        if not 1 <= login <= 10**12 or not 1 <= len(server) <= 100 or "\x00" in server:
            raise ValueError("Identifiant ou serveur invalide")
        if not isinstance(password, str) or not 1 <= len(password) <= 200 or "\x00" in password:
            raise ValueError("Entre le mot de passe du compte")
        return {"label": label, "kind": kind, "access": access, "login": login, "server": server, "password": password,
                "terminal": spec.get("terminal") or "dedicated"}

    def _terminal(self, terminal: str, account_id: str, *, create: bool) -> tuple[str | None, bool]:
        """(path, dedicated). "dedicated" makes a private copy of the main MetaTrader; otherwise the path of an installed one."""
        if terminal == "dedicated":
            source = self.primary_terminal or (find_terminals() or [{}])[0].get("path")
            if not source:
                raise ValueError("Aucun MetaTrader trouvé sur cet ordinateur pour en faire une copie")
            if not create:
                return str(self.terminals_dir / account_id / Path(source).name), True
            return str(make_dedicated_terminal(Path(source), self.terminals_dir / account_id)), True
        installed = {t["path"] for t in find_terminals()}
        if terminal not in installed:
            raise ValueError("Ce MetaTrader n'est pas dans la liste des MetaTrader installés")
        if self.primary_terminal and Path(terminal) == Path(self.primary_terminal):
            raise ValueError("Ce MetaTrader est utilisé par le compte principal : choisis-en un autre ou une copie dédiée")
        return terminal, False

    def _check(self, spec, path, portable) -> dict:
        module = self._mt5()
        run = lambda: check_connection(module, kind=spec["kind"], login=spec["login"], server=spec["server"], password=spec["password"],
                                       terminal_path=path, portable=portable, access=spec["access"])
        if self.lock is not None:
            with self.lock:  # one MetaTrader user at a time: the pilot is never interrupted halfway
                return run()
        return run()

    # -- the operations
    def test(self, raw: dict) -> dict:
        """Connect with what was typed, show what was found, save nothing."""
        spec = self._spec(raw)
        path, dedicated = self._terminal(spec["terminal"], "test", create=False)
        if dedicated:
            raise ValueError("Pour tester sans enregistrer, choisis un MetaTrader déjà installé ; la copie dédiée est créée à l'enregistrement")
        return self._check(spec, path, False)

    def create(self, raw: dict, author: str) -> dict:
        spec = self._spec(raw)
        account_id = uuid.uuid4().hex[:12]
        path, dedicated = self._terminal(spec["terminal"], account_id, create=True)
        try:
            check = self._check(spec, path, dedicated)
        except Exception:
            if dedicated:
                shutil.rmtree(self.terminals_dir / account_id, ignore_errors=True)  # no half-made copy is kept
            raise
        self.vault.put(f"account-{account_id}", spec["password"])
        with self.store.journal.connect() as db:
            db.execute("INSERT INTO accounts(account_id,label,kind,login,server,access,terminal_path,secret_source,active,dedicated,created_at,last_check) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (account_id, spec["label"], spec["kind"], spec["login"], spec["server"], spec["access"], path or "", "vault", 0,
                        int(dedicated), datetime.now(timezone.utc).isoformat(), json.dumps(check)))
        self.store.journal.log("account.connected", account_id, {"label": spec["label"], "kind": spec["kind"], "login": spec["login"],
                                                                  "server": spec["server"], "access": spec["access"], "author": author})
        return self._public(self.get(account_id))

    def recheck(self, account_id: str, author: str) -> dict:
        row = self.get(account_id)
        if row["secret_source"] == "env":
            raise ValueError("Le compte principal se vérifie au démarrage du pilote")
        password = self.vault.get(f"account-{account_id}")
        if not password:
            raise ValueError("Mot de passe introuvable : remplace-le")
        spec = {"kind": row["kind"], "login": row["login"], "server": row["server"], "password": password, "access": row["access"]}
        check = self._check(spec, row["terminal_path"] or None, bool(row["dedicated"]))
        with self.store.journal.connect() as db:
            db.execute("UPDATE accounts SET last_check=? WHERE account_id=?", (json.dumps(check), account_id))
        return self._public(self.get(account_id))

    def update(self, account_id: str, patch: dict, author: str) -> dict:
        row = self.get(account_id)
        changes = {}
        if "label" in patch:
            label = str(patch["label"]).strip()
            if not 1 <= len(label) <= 60:
                raise ValueError("Nom invalide")
            changes["label"] = label
        if "active" in patch:
            if not isinstance(patch["active"], bool):
                raise ValueError("« Actif » doit être vrai ou faux")
            if patch["active"] and row["access"] == "investor":
                raise ValueError("Un compte en lecture seule ne peut pas être actif : il ne peut passer aucun ordre")
            changes["active"] = int(patch["active"])
        if patch.get("password"):
            if row["secret_source"] == "env":
                raise ValueError("Le mot de passe du compte principal se change dans .env.local")
            spec = {"kind": row["kind"], "login": row["login"], "server": row["server"], "password": patch["password"], "access": row["access"]}
            check = self._check(spec, row["terminal_path"] or None, bool(row["dedicated"]))
            self.vault.put(f"account-{account_id}", patch["password"])
            changes["last_check"] = json.dumps(check)
        if not changes:
            raise ValueError("Rien à modifier")
        with self.store.journal.connect() as db:
            db.execute("UPDATE accounts SET " + ",".join(f"{k}=?" for k in changes) + " WHERE account_id=?", (*changes.values(), account_id))
        self.store.journal.log("account.updated", account_id, {"fields": sorted(k for k in changes if k != "last_check") +
                                                                (["password"] if patch.get("password") else []), "author": author})
        return self._public(self.get(account_id))

    def delete(self, account_id: str, author: str) -> None:
        row = self.get(account_id)
        if row["secret_source"] == "env":
            raise ValueError("Le compte principal est défini dans .env.local : il ne se supprime pas ici")
        self.vault.delete(f"account-{account_id}")
        if row["dedicated"]:
            shutil.rmtree(self.terminals_dir / account_id, ignore_errors=True)
        with self.store.journal.connect() as db:
            db.execute("DELETE FROM accounts WHERE account_id=?", (account_id,))
        self.store.journal.log("account.deleted", account_id, {"label": row["label"], "login": row["login"], "author": author})

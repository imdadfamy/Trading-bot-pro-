"""The pilot's accounts: each connected DEMO account that is switched on runs its own systems, with its own settings and its own orders.

The analysis is common (the director answers once and every account uses the answer); what an account does with it is its own:
its own executor (its login, its MetaTrader), its own scoped store (settings, engine state, orders, cycles), its own grid engine.
The main account (the one of ``.env.local``) is not here: it keeps running through the pilot exactly as before.

Safety: an executor only works on a DEMO account (the connection refuses any other), an account that is not "active", read-only or
without a password gets no runtime, and nothing starts by itself: a system runs on an account only after the operator switched it on.
"""
from __future__ import annotations

import json
import threading
import time

from .account_scope import ScopedStore
from .autopilot import Autopilot, get_config
from .autopilot_grid import GridEngine

REFRESH_SECONDS = 30.0


class AccountPilot:
    """What the engines need from the pilot, for one account. Everything not its own (candles, clock, the models, the lock that serialises
    every use of MetaTrader, the calendar) is the pilot's."""

    def __init__(self, base, account_id: str, executor):
        self._base = base
        self.account_id = account_id
        self.store = ScopedStore(base.store, account_id)
        self.executor = executor
        self._grid = None

    def __getattr__(self, name):
        return getattr(self._base, name)

    def reconcile_orders(self) -> dict:
        """Follow this account's open orders (the executor reads and books them through the scoped store)."""
        if self.executor is None or not self.store.open_orders():
            return {"checked": 0}
        with self._base._lock:
            return self.executor.reconcile(self.store, now=self._base.clock(), offset_hours=self._base.offset_hours)

    def grid_engine(self) -> GridEngine:
        if self._grid is None:
            self._grid = GridEngine(self)
        return self._grid

    # The single orders are the pilot's own code, run on this account: the same methods, bound to this account's store and executor.
    _execute_arms = Autopilot._execute_arms

    def _orders_stopped(self) -> bool:
        """An account's single orders have their own switch: the main account leaving the automatic orders does not stop them, an emergency does."""
        return self.store.killed(for_grid=True)

    _opposite_signal = Autopilot._opposite_signal
    _members_of = Autopilot._members_of
    _live_profit = Autopilot._live_profit

    def solo_enabled(self) -> bool:
        return bool((get_config(self.store).get("solo") or {}).get("enabled"))

    def execute_single(self, symbol, cycle_id, plan, step, now) -> dict:
        """The order of the execution arm for this cycle, on this account, with this account's settings and safeguards."""
        summary: dict = {}
        self._execute_arms(symbol, cycle_id, plan, step, get_config(self.store), summary, now)
        return summary


class AccountRuntimes:
    def __init__(self, pilot, accounts, *, executor_factory=None, refresh_seconds: float = REFRESH_SECONDS, monotonic=time.monotonic):
        self.pilot, self.accounts = pilot, accounts
        self._factory = executor_factory or self._build_executor
        self._pilots: dict[str, AccountPilot] = {}
        self._refresh_seconds, self._monotonic = refresh_seconds, monotonic
        self._refreshed: float | None = None
        self._lock = threading.RLock()

    # -- who runs
    def _build_executor(self, row: dict):
        from .autopilot_exec import Executor
        password = self.accounts.vault.get(f"account-{row['account_id']}")
        if not password:
            raise RuntimeError("mot de passe introuvable")
        return Executor(self.accounts._mt5(), int(row["login"]), row["server"], password, row["terminal_path"] or None,
                        portable=bool(row["dedicated"]), ignore_mode_stop=True)

    def refresh(self, force: bool = False) -> None:
        """Bring the runtimes in line with the registry: one per active DEMO account that can trade, none for the others."""
        now = self._monotonic()
        with self._lock:
            if not force and self._refreshed is not None and now - self._refreshed < self._refresh_seconds:
                return
            self._refreshed = now
            wanted = {row["account_id"]: row for row in self.accounts.runnable()}
            for account_id in list(self._pilots):
                if account_id not in wanted:
                    del self._pilots[account_id]  # switched off or deleted: its engines stop being driven (an open cycle stays at the broker)
            for account_id, row in wanted.items():
                if account_id in self._pilots:
                    continue
                try:
                    self._pilots[account_id] = AccountPilot(self.pilot, account_id, self._factory(row))
                except Exception as exc:  # noqa: BLE001 - one account that cannot start never stops the others
                    self.pilot.store.journal.log("account.runtime_failed", account_id, {"error": type(exc).__name__, "message": str(exc)[:160]})

    def pilots(self) -> list[AccountPilot]:
        with self._lock:
            return list(self._pilots.values())

    # -- the passes
    def _each(self, name: str, action) -> None:
        for account_pilot in self.pilots():
            try:
                action(account_pilot)
            except Exception as exc:  # noqa: BLE001 - an account never stops the pilot or another account
                self.pilot.store.journal.log("autopilot.error", f"account:{account_pilot.account_id}",
                                             {"where": name, "error": type(exc).__name__, "message": str(exc)[:200]})

    def tick(self) -> None:
        """One scheduling pass for every account: its grid (real cycles, no simulation: the simulations belong to the main account)."""
        self.refresh()
        self._each("grid", lambda ap: ap.grid_engine().tick())

    def follow_open(self) -> None:
        """The fast lane: the open real cycles of every account."""
        self._each("grid-fast", lambda ap: ap.grid_engine().follow_open() if ap.grid_engine().has_open_real() else 0)

    def execute_single(self, symbol, cycle_id, plan, step, now, summary) -> None:
        """Called from the analysis of an instrument (the pilot holds its lock): each account whose single orders are on may take the order."""
        done = {}
        for account_pilot in self.pilots():
            try:
                if account_pilot.solo_enabled():
                    done[account_pilot.account_id] = account_pilot.execute_single(symbol, cycle_id, plan, step, now).get("orders", {})
            except Exception as exc:  # noqa: BLE001 - one account never stops the analysis or another account
                self.pilot.store.journal.log("autopilot.error", f"account:{account_pilot.account_id}",
                                             {"where": "solo", "error": type(exc).__name__, "message": str(exc)[:200]})
        if done:
            summary["accounts"] = done

    def reconcile(self) -> None:
        self._each("reconcile", lambda ap: ap.reconcile_orders())

    def has_open_real(self) -> bool:
        return any(ap.grid_engine().has_open_real() for ap in self.pilots())

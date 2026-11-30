"""One account's view of the store: the engines (grid, single orders) work on it exactly as they work on the main store.

A scoped store keeps what belongs to an account apart: its settings and its engines' state (keys are prefixed with the account),
its orders and its grid cycles (stamped and filtered by account). What is common to every account stays common: the director's
answers and the rate limit of its analyses (``SHARED_PREFIXES``: one analysis serves all accounts, the cost does not multiply),
the journal (its events carry the account), the emergency stop, the news and the AI budget.

The main account does not use this: it keeps the unprefixed keys and the rows stamped ``principal``, exactly as before.
"""
from __future__ import annotations

SHARED_PREFIXES = ("grid:direction:", "grid:analyses:")
MAIN = "principal"


class ScopedJournal:
    """The journal, with the account added to every event it is given."""

    def __init__(self, journal, account_id: str):
        self._journal, self._account = journal, account_id

    def log(self, kind, correlation_id, payload=None):
        body = dict(payload or {})
        body.setdefault("account", self._account)
        return self._journal.log(kind, correlation_id, body)

    def __getattr__(self, name):
        return getattr(self._journal, name)


class ScopedStore:
    def __init__(self, store, account_id: str):
        if not account_id or account_id == MAIN:
            raise ValueError("the main account uses the store itself")
        self._store, self.account_id = store, account_id
        self.journal = ScopedJournal(store.journal, account_id)

    # -- keys
    def _key(self, name: str) -> str:
        return name if name.startswith(SHARED_PREFIXES) else f"acct:{self.account_id}:{name}"

    def state_get(self, name, default=None):
        return self._store.state_get(self._key(name), default)

    def state_set(self, name, value):
        return self._store.state_set(self._key(name), value)

    # -- rows
    def open_orders(self, account_id=None):
        return self._store.open_orders(self.account_id)

    def record_order(self, **kwargs):
        kwargs["account_id"] = self.account_id
        return self._store.record_order(**kwargs)

    def record_grid_cycle(self, **kwargs):
        kwargs["account_id"] = self.account_id
        return self._store.record_grid_cycle(**kwargs)

    def grid_cycles(self, **kwargs):
        kwargs["account_id"] = self.account_id
        return self._store.grid_cycles(**kwargs)

    # everything else (emergency stop, costs, news, direction marks, close_order, basket_*) is common or keyed by a unique id
    def __getattr__(self, name):
        return getattr(self._store, name)

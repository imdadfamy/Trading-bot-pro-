"""Automatic orders on the MT5 DEMO account, sent by the pilot when the operator switched on "demo_auto".

This is the only automatic path to ``order_send``. Every order must pass, in this order:

1. the mode is ``demo_auto`` and the stop on new entries is lifted (the emergency stop blocks new entries at once);
2. no scheduled US announcement window for gold (strict calendar) and the account is DEMO;
3. the terminal's "Trading algo" switch is on (the operator's own switch: never touched by the bot);
4. a live tick, recent and with a spread within the limit; no open position of the project on the symbol;
5. the real risk engine (``check_risk``) approves with the real equity, the real daily loss and the real open risk,
   then the broker's ``order_check`` accepts the exact request;
6. stop-loss and target are set at the broker, and their presence is verified after the fill: a position
   without protection is closed at once, the stop on new entries is armed and an alert is raised.

An uncertain outcome (no answer after sending) arms the stop on new entries and is never resent. Positions
live on their broker-side stop and target; one that outlives the strategy's horizon is closed at market,
exactly as its simulated twin is. Nothing here changes a strategy: it executes the choice of the arms named in
the pilot's ``execution_arms`` setting.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN

from .autopilot_features import has_family_word
from .broker import MAGIC, MT5DemoBroker, execute_demo, reconcile_demo_ticket
from .core import Action, Instrument, Limits, RiskState, Signal, Snapshot, check_risk, utcnow
from .mt5_send import SEND_ALLOWED
from .mt5_status import ReadOnlyMT5, connect_demo

DEAL_OUT = (1, 2, 3)  # DEAL_ENTRY_OUT, INOUT, OUT_BY
CASH_FLOW_DEALS = (2, 3, 5, 6)  # MT5 deal types: balance operation, credit, correction, bonus: money in or out, not a trade
REASONS = {0: "terminal", 1: "mobile", 2: "web", 3: "programme", 4: "stop", 5: "objectif", 6: "appel de marge"}
MAX_TICK_AGE_SECONDS = 15.0
AUTO_SPREAD_SHARE = 0.20  # automatic spread ceiling, as a share of the stop (the stop is ~10 median spreads: 10% refused half the quotes)
CLOCK_SKEW_SECONDS = 90.0  # a broker clock may run slightly fast or slow; a live, advancing tick within this band is fresh
LIVE_WAIT_SECONDS = 4.0


class Refused(RuntimeError):
    """A safeguard stopped the order before ``order_send``. ``code`` is a short machine-readable reason."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Executor:
    module: object
    login: int
    server: str
    password: str | None = None
    terminal_path: str | None = None
    timeout_ms: int = 20000
    portable: bool = False  # the terminal is a private copy of MetaTrader (see connect_demo)
    # An account other than the main one has its own switches: the main account leaving the automatic orders (kill reason "mode_change") does not stop it,
    # only the emergency stop does (the same rule as the grid's).
    ignore_mode_stop: bool = False
    sleep: object = time.sleep
    live_wait_seconds: float = LIVE_WAIT_SECONDS

    # ------------------------------------------------------------------ helpers
    def _fresh_tick(self, mt5, symbol, offset, now):
        """The latest tick, if the quote is really live. Returns ``(tick, age_seconds)``, or raises Refused.

        Normally the tick's age is measured against the local clock. But a broker's clock can differ from UTC by a
        few seconds (seen: a synthetic-index server 25 s ahead), which made every fresh tick look like it came from
        the future. When the age is out of the normal window, liveness is proven instead: the feed must deliver a
        NEWER tick while we watch (a frozen or closed market does not), and its time must stay within a sane band.
        """
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise Refused("no_tick", "No tick available: the market may be closed")

        def age_of(item) -> float:
            return now.timestamp() - (getattr(item, "time", 0) - offset)
        age = age_of(tick)
        if -2 <= age <= MAX_TICK_AGE_SECONDS:
            return tick, age
        waited = 0.0
        while waited < self.live_wait_seconds:
            self.sleep(0.5)
            waited += 0.5
            newer = mt5.symbol_info_tick(symbol)
            if newer is not None and (getattr(newer, "time_msc", 0), getattr(newer, "time", 0)) > (
                    getattr(tick, "time_msc", 0), getattr(tick, "time", 0)):
                moved = age_of(newer) + waited  # the local clock moved on while we waited: compare like with like
                if abs(moved) <= CLOCK_SKEW_SECONDS:
                    return newer, moved
                break
        raise Refused("stale_quote", f"The latest tick is {age:.0f} s old (or not moving): no order on a stale quote")

    def _connect(self):
        mt5 = ReadOnlyMT5(self.module, SEND_ALLOWED)
        account = connect_demo(mt5, expected_login=self.login, server=self.server, password=self.password,
                               terminal_path=self.terminal_path, timeout_ms=self.timeout_ms, portable=self.portable)
        return mt5, account

    @staticmethod
    def _ours(mt5):
        positions = mt5.positions_get()
        if positions is None:
            raise Refused("account_unreadable", "Positions could not be read: nothing is sent when the account state is unknown")
        return [p for p in positions if getattr(p, "magic", None) == MAGIC]

    @staticmethod
    def _slots(mine, store, exclude=frozenset()) -> int:
        """Positions counted against the limit: a grid cycle (a group of positions) takes ONE slot, not one per member."""
        basket_of = {o["position_ticket"]: o.get("basket_id") for o in store.open_orders()}
        singles, baskets = 0, set()
        for position in mine:
            ticket = getattr(position, "ticket", None)
            if ticket in exclude:
                continue
            if basket_of.get(ticket):
                baskets.add(basket_of[ticket])
            else:
                singles += 1
        return singles + len(baskets)

    @staticmethod
    def _open_risk(mt5, positions, equity, max_open_risk) -> float:
        total = 0.0
        for p in positions:
            info = mt5.symbol_info(p.symbol)
            sl = getattr(p, "sl", 0) or 0
            if info is None or sl <= 0:  # unknown or unprotected: count it as using all the capacity
                return equity * max_open_risk
            total += abs(p.price_open - sl) / info.trade_tick_size * info.trade_tick_value * p.volume
        return total

    @staticmethod
    def _daily_start_equity(mt5, account, now, offset_seconds) -> float:
        """Equity at the start of the UTC day = balance minus what was realised since then.

        When money was put in or taken out today (a deposit, or the demo balance reset: deal types balance, credit, correction and
        bonus), the day starts again at the LAST of those operations: only the trades closed after it count. Otherwise a demo account
        reset to 10 000 after a losing morning kept being measured against the losses from before the reset (the history stays), so the
        account looked 20 % down and every automatic order was refused until the next UTC day."""
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        deals = mt5.history_deals_get(start - timedelta(hours=14), now + timedelta(hours=14))
        if deals is None:
            raise Refused("account_unreadable", "Deal history could not be read: the daily loss cannot be measured")
        today = [d for d in deals if getattr(d, "time", 0) - offset_seconds >= start.timestamp()]
        flows = [getattr(d, "time", 0) for d in today if getattr(d, "type", None) in CASH_FLOW_DEALS]
        since = max(flows) if flows else None  # the day starts again here
        realised = 0.0
        for d in today:
            if getattr(d, "type", None) in (0, 1) and (since is None or getattr(d, "time", 0) > since):
                realised += (getattr(d, "profit", 0) or 0) + (getattr(d, "commission", 0) or 0) + \
                            (getattr(d, "swap", 0) or 0) + (getattr(d, "fee", 0) or 0)
        return float(account.balance) - realised

    def account_summary(self) -> dict:
        """Capital and equity of the demo account, for the dashboard (read only)."""
        mt5, account = self._connect()
        try:
            return {"balance": round(float(account.balance), 2), "equity": round(float(account.equity), 2),
                    "currency": getattr(account, "currency", "USD"), "login_masked": "*" * 5 + str(account.login)[-3:]}
        finally:
            mt5.shutdown()

    def positions_snapshot(self, offset_hours: float = 0.0) -> list[dict]:
        """Live view of the positions of this project (read only): price, floating result, stop and target."""
        mt5, _ = self._connect()
        try:
            rows = []
            for p in self._ours(mt5):
                opened = getattr(p, "time", 0) or 0
                rows.append({
                    "ticket": getattr(p, "ticket", None), "symbol": p.symbol, "side": "BUY" if getattr(p, "type", 0) == 0 else "SELL",
                    "volume": p.volume, "price_open": p.price_open, "price_current": getattr(p, "price_current", None),
                    "sl": getattr(p, "sl", 0) or 0, "tp": getattr(p, "tp", 0) or 0,
                    "profit": round((getattr(p, "profit", 0) or 0) + (getattr(p, "swap", 0) or 0), 2),
                    "opened_at": datetime.fromtimestamp(opened - offset_hours * 3600, tz=timezone.utc).isoformat() if opened else None})
            return rows
        finally:
            mt5.shutdown()

    def grid_view(self, symbol: str, offset_hours: float = 0.0) -> dict:
        """What the grid needs in ONE connection (read only): the quote, the money per price unit per lot, the account and
        the project's positions on this instrument with their floating result."""
        mt5, account = self._connect()
        try:
            info, tick = mt5.symbol_info(symbol), mt5.symbol_info_tick(symbol)
            if info is None or tick is None:
                raise Refused("no_tick", f"No quote for {symbol}: the market may be closed")
            rows = []
            for p in self._ours(mt5):
                if p.symbol != symbol:
                    continue
                rows.append({"ticket": getattr(p, "ticket", None), "side": "BUY" if getattr(p, "type", 0) == 0 else "SELL",
                             "volume": p.volume, "price_open": p.price_open, "price_current": getattr(p, "price_current", None),
                             "sl": getattr(p, "sl", 0) or 0, "tp": getattr(p, "tp", 0) or 0,
                             "profit": round((getattr(p, "profit", 0) or 0) + (getattr(p, "swap", 0) or 0), 2),
                             "time": getattr(p, "time", 0) or 0})
            return {"bid": tick.bid, "ask": tick.ask, "vpu": float(info.trade_tick_value) / float(info.trade_tick_size),
                    "equity": float(getattr(account, "equity", None) or getattr(account, "balance", 0)),
                    "digits": int(getattr(info, "digits", 2)), "volume_min": float(info.volume_min),
                    "volume_step": float(info.volume_step), "volume_max": float(info.volume_max), "positions": rows,
                    "tick_size": float(info.trade_tick_size)}
        finally:
            mt5.shutdown()

    def close_position_by_ticket(self, store, ticket: int, *, reason: str) -> dict:
        """Close ONE position of this project at market (works with the emergency stop active: it only reduces risk)."""
        mt5, _ = self._connect()
        try:
            target = [p for p in self._ours(mt5) if getattr(p, "ticket", None) == ticket]
            if not target:
                return {"status": "not_open"}
            result = self._close(mt5, target[0])
            store.journal.log("autopilot.closed_by_opposite_signal", str(ticket), {"symbol": target[0].symbol, "reason": reason,
                                                                                    "result": result.get("status")})
            return result
        finally:
            mt5.shutdown()

    def close_all(self, store, *, author: str, now: datetime) -> dict:
        """Close every position of this project, then arm the stop on new entries so that nothing reopens at once."""
        mt5, _ = self._connect()
        closed = []
        try:
            for p in self._ours(mt5):
                closed.append({"ticket": getattr(p, "ticket", None), "symbol": p.symbol, **self._close(mt5, p)})
        finally:
            mt5.shutdown()
        store.set_killed()
        store.journal.log("autopilot.close_all", "global", {"author": author, "positions": len(closed),
                                                             "sent": sum(1 for c in closed if c.get("status") == "sent")})
        return {"closed": closed}

    # ------------------------------------------------------------------ sending
    def send(self, store, *, decision_id: str, symbol: str, side: str, arm: str, plan: dict, limits: Limits, risk: dict,
             ai_spend: float, offset_hours: float, now: datetime, halt: str | None, rationale: str = "",
             basket: dict | None = None) -> dict:
        """One attempt for one decision. Returns a report; never raises for a refusal."""
        try:
            return self._send(store, decision_id=decision_id, symbol=symbol, side=side, arm=arm, plan=plan,
                              limits=limits, risk=risk, ai_spend=ai_spend, offset_hours=offset_hours, now=now,
                              halt=halt, rationale=rationale, basket=basket)
        except Refused as refusal:
            store.record_order(decision_id=decision_id, symbol=symbol, arm=arm, side=side, state="refused",
                               detail={"code": refusal.code, "message": str(refusal)}, opened_at=now, keep_existing=True,
                               basket_id=basket["id"] if basket else None)
            store.journal.log("autopilot.order_refused", decision_id,
                              {"symbol": symbol, "arm": arm, "code": refusal.code, "message": str(refusal)[:200]})
            return {"state": "refused", "code": refusal.code, "message": str(refusal)}

    def close_tickets(self, store, tickets, *, reason: str) -> dict:
        """Close several positions of this project at market through ONE connection (a grid cycle closing as a whole)."""
        mt5, _ = self._connect()
        try:
            wanted = set(int(t) for t in tickets)
            sent = missing = failed = 0
            for position in self._ours(mt5):
                if getattr(position, "ticket", None) not in wanted:
                    continue
                if self._close(mt5, position).get("status") == "sent":
                    sent += 1
                else:
                    failed += 1
            missing = len(wanted) - sent - failed
            store.journal.log("autopilot.group_close", reason[:60], {"requested": len(wanted), "sent": sent,
                                                                      "failed": failed, "not_open": missing})
            return {"status": "sent" if failed == 0 else "partial", "sent": sent, "failed": failed, "not_open": missing}
        finally:
            mt5.shutdown()

    def _send(self, store, *, decision_id, symbol, side, arm, plan, limits, risk, ai_spend, offset_hours, now, halt,
              rationale, basket=None) -> dict:
        if store.killed(for_grid=bool(basket) or self.ignore_mode_stop):  # the grid has its own switch: switching the automatic orders off does not stop it
            raise Refused("stopped", "The stop on new entries is active")
        if store.journal.intent(decision_id) is not None:  # idempotence: one decision, one attempt, ever
            raise Refused("duplicate", "This decision already has an order intent: never resent")
        if halt:
            raise Refused("announcement", f"Caution window: {halt}")
        try:
            mt5, account = self._connect()
        except RuntimeError as exc:
            raise Refused("terminal", f"MetaTrader unavailable: {exc}") from exc
        try:
            terminal = mt5.terminal_info()
            if not getattr(terminal, "trade_allowed", False):
                raise Refused("trading_algo_off", "'Trading algo' is off in MetaTrader: switch it on yourself (Ctrl+E)")
            if not getattr(account, "trade_allowed", True):
                raise Refused("account", "The account does not allow trading")
            info = mt5.symbol_info(symbol)
            if info is None:
                raise Refused("symbol", f"Symbol {symbol} not found on this account")
            if not getattr(info, "visible", False):
                mt5.symbol_select(symbol, True)
            mine = self._ours(mt5)
            members = set(basket["tickets"]) if basket else set()  # the positions of the grid cycle being built are not "in the way"
            grouped = {o["position_ticket"] for o in store.open_orders() if o.get("basket_id")}
            # A single order and a grid cycle are independent systems: each one only meets, and counts the risk of, its own kind
            # (one single position per instrument; one grid cycle per instrument), so both can work the same instrument.
            same_kind = [p for p in mine if (getattr(p, "ticket", None) in grouped) == bool(basket)
                         and getattr(p, "ticket", None) not in members]
            if any(p.symbol == symbol for p in same_kind):
                raise Refused("position_open", f"A position of the project is already open on {symbol}")
            offset = offset_hours * 3600
            # The cycle's clock is a few seconds old by now (model calls, connection): the quote's age is measured against
            # the present, and the broker layer insists on a quote and a signal stamped within seconds of the send.
            now = max(now, utcnow())
            tick, _ = self._fresh_tick(mt5, symbol, offset, now)
            now = max(now, utcnow())  # the liveness wait may have taken a few seconds more
            equity = float(getattr(account, "equity", None) or getattr(account, "balance", 0))
            daily_start = self._daily_start_equity(mt5, account, now, offset)
            open_risk = self._open_risk(mt5, same_kind, equity, limits.max_open_risk)  # the cycle being built will be re-stopped as one

            buy = side == "BUY"
            point = float(info.point)
            spread = max(0.0, tick.ask - tick.bid)
            minimum = (getattr(info, "trade_stops_level", 0) or 0) * point + spread
            distance = max(plan["stop_distance"], 1.5 * minimum, 10 * point)  # never below the broker's real minimum
            digits = int(getattr(info, "digits", 2))
            price = tick.ask if buy else tick.bid
            stop = round(price - distance if buy else price + distance, digits)
            target = round(price + plan["reward_multiple"] * distance if buy else price - plan["reward_multiple"] * distance, digits)
            cycle = f"auto-{decision_id[:12]}"
            signal = Signal(decision_id, cycle, symbol, Action.BUY if buy else Action.SELL, now, now + timedelta(seconds=60),
                            arm, "0.2.0", rationale[:500] or f"decision of arm {arm}", price, stop, target,
                            status="validated", horizon=f"{plan['horizon_bars']} bars",
                            invalidation="New critical event, stale quote or changed market snapshot")
            quote = Snapshot(cycle, symbol, tick.bid, tick.ask, now)
            # On the side a spike runs against (a sell on Boom, a buy on Crash, either side on Jump/DEX) the stop can be
            # jumped: size as if half a stop more could be lost, so the planned risk is not understated.
            adverse = ((has_family_word(symbol, ("boom",)) and not buy) or (has_family_word(symbol, ("crash",)) and buy)
                       or has_family_word(symbol, ("jump", "dex")))
            slippage_ticks = float(risk.get("slippage_ticks", 0.0))
            if adverse:
                slippage_ticks = max(slippage_ticks, 0.5 * distance / float(info.trade_tick_size))
            instrument = Instrument(float(info.trade_tick_size), float(info.trade_tick_value), float(info.volume_min),
                                    float(info.volume_max), float(info.volume_step),
                                    float(risk.get("commission_per_lot", 0.0)), slippage_ticks)
            fixed = risk.get("fixed_lot")
            if basket and basket.get("member_lot"):
                fixed = basket["member_lot"]  # a grid position: the cycle's own lot, whatever the general risk setting
            # Spreads live on very different price scales: 0 means automatic, a spread of at most 20% of the stop.
            ceiling = limits.max_spread if limits.max_spread > 0 else AUTO_SPREAD_SHARE * distance
            effective = replace(limits, max_spread=ceiling)
            if fixed:
                effective = replace(effective, risk_per_trade=limits.max_open_risk)
            state = RiskState(equity, daily_start, open_risk, self._slots(mine, store, members), ai_spend, killed=False,
                              broker_connected=True, demo_account=True)
            decision = check_risk(signal, quote, instrument, state, effective, now)
            if not decision.approved:
                raise Refused("risk", f"Risk engine refused: {decision.reason}")
            volume = decision.volume
            if fixed:
                step = Decimal(str(info.volume_step))
                volume = float((Decimal(str(fixed)) / step).to_integral_value(rounding=ROUND_DOWN) * step)
                per_lot = ((abs(price - stop) / instrument.tick_size + instrument.expected_slippage_ticks) * instrument.tick_value
                           + instrument.commission_per_lot_round_trip)
                if volume < instrument.volume_min or volume > instrument.volume_max:
                    raise Refused("fixed_lot", f"Fixed lot {fixed} is outside the broker's limits")
                if volume * per_lot > equity * limits.max_open_risk - open_risk:
                    raise Refused("fixed_lot", "Fixed lot risks more than the aggregate risk capacity")
            decision = replace(decision, volume=volume)

            store.snapshot(quote)  # every order is tied to a journaled snapshot and signal
            store.signal(signal)
            broker = MT5DemoBroker(mt5, demo_execution_enabled=True)
            error = result = None
            try:
                result = execute_demo(signal, decision, quote, broker, store.journal)
            except Exception as exc:  # the journal holds the exact state; never resend
                error = f"{type(exc).__name__}: {exc}"
            intent = store.journal.intent(decision_id) or {}
            sent = intent.get("state") not in (None, "reserved", "preflight_rejected")
            report = {"symbol": symbol, "side": side, "volume": volume, "price": price, "stop_loss": stop,
                      "take_profit": target, "arm": arm, "intent_state": intent.get("state"), "error": error}
            if not sent:
                raise Refused("broker", f"Order not sent: {error or 'preflight failed'}")
            if error is not None or not result or not result.get("ticket") or result.get("status") not in ("accepted", "partial"):
                state_name = "uncertain" if error is not None or (result or {}).get("status") == "uncertain" else "rejected"
                store.record_order(decision_id=decision_id, symbol=symbol, arm=arm, side=side, volume=volume,
                                   state=state_name, entry=price, stop_loss=stop, take_profit=target, opened_at=now,
                                   detail={"error": error, "result": result}, basket_id=basket["id"] if basket else None)
                if state_name == "uncertain":  # never resend, never continue blindly
                    store.set_killed()
                    store.add_alert("order_uncertain", f"Résultat incertain sur {symbol} ({arm}) : vérifier MetaTrader. "
                                    "Arrêt des nouvelles entrées activé.")
                    store.journal.log("autopilot.order_uncertain", decision_id, {"symbol": symbol, "arm": arm, "error": error})
                return {**report, "state": state_name}
            ticket = int(result["ticket"])
            try:
                report["reconciliation"] = reconcile_demo_ticket(signal, broker, store.journal,
                                                                 expected_account_login=int(account.login))
            except Exception as exc:  # read-only check only: the position exists either way
                report["reconciliation"] = f"à vérifier à la main : {exc}"
            store.record_order(decision_id=decision_id, symbol=symbol, arm=arm, side=side, volume=volume,
                               ticket=ticket, position_ticket=ticket, state="open", entry=price, stop_loss=stop,
                               take_profit=target, opened_at=now, max_age_seconds=int(plan["max_age_seconds"]),
                               detail={"reconciliation": str(report["reconciliation"])[:200]},
                               basket_id=basket["id"] if basket else None)
            store.journal.log("autopilot.order_sent", decision_id,
                              {"symbol": symbol, "arm": arm, "side": side, "volume": volume, "ticket": ticket})
            protected = self._verify_protection(mt5, store, symbol=symbol, ticket=ticket, decision_id=decision_id)
            return {**report, "state": "open" if protected else "closed_unprotected", "ticket": ticket}
        finally:
            mt5.shutdown()

    # ------------------------------------------------------------------ protection and closing
    def _verify_protection(self, mt5, store, *, symbol, ticket, decision_id) -> bool:
        for p in self._ours(mt5):
            if getattr(p, "ticket", None) == ticket:
                if (getattr(p, "sl", 0) or 0) > 0 and (getattr(p, "tp", 0) or 0) > 0:
                    return True
                self._close(mt5, p)
                store.close_order(decision_id, state="closed_unprotected", profit=None, reason="sans protection",
                                  now=datetime.now(timezone.utc))
                store.set_killed()
                store.add_alert("position_unprotected", f"Position {ticket} sur {symbol} sans stop ou objectif : "
                                "fermée, arrêt des nouvelles entrées activé.")
                store.journal.log("autopilot.position_unprotected", decision_id, {"symbol": symbol, "ticket": ticket})
                return False
        return True  # not visible yet: the next reconciliation checks it again

    def move_stops(self, store, moves: list[dict]) -> list[dict]:
        """Tighten the stop of open positions of this project (never loosen it, never touch the target), on one connection.

        Each move is ``{ticket, symbol, side, new_sl, peak_r}``. A refusal or an error leaves the previous stop in place, which
        is still a valid protection: it is journaled and retried later, and never arms the emergency stop."""
        try:
            mt5, _ = self._connect()
        except RuntimeError:
            return [{"ticket": m["ticket"], "status": "no_connection"} for m in moves]
        results = []
        try:
            positions = {getattr(p, "ticket", None): p for p in self._ours(mt5)}
            for move in moves:
                try:
                    results.append(self._move_one(mt5, store, positions.get(move["ticket"]), move))
                except Exception as exc:  # noqa: BLE001 - the old stop stays; one bad position must not block the others
                    store.journal.log("autopilot.stop_move_failed", str(move["ticket"]),
                                      {"symbol": move.get("symbol"), "error": type(exc).__name__, "message": str(exc)[:160]})
                    results.append({"ticket": move["ticket"], "status": "failed"})
        except Refused:
            results += [{"ticket": m["ticket"], "status": "no_connection"} for m in moves[len(results):]]
        finally:
            mt5.shutdown()
        return results

    def set_targets(self, store, moves: list[dict]) -> list[dict]:
        """Bring the broker-side TARGET of the positions of a grid cycle to one common price (the stop is kept as it is).

        Each move is ``{ticket, symbol, side, new_tp}``. The broker then closes every member at its own speed, whatever the pilot
        is busy with. A target too close to the quote (the broker keeps a minimum distance) or on the wrong side is not sent:
        the pilot's own follow-up closes the cycle at the market, and the previous target stays in place."""
        try:
            mt5, _ = self._connect()
        except RuntimeError:
            return [{"ticket": m["ticket"], "status": "no_connection"} for m in moves]
        results = []
        try:
            positions = {getattr(p, "ticket", None): p for p in self._ours(mt5)}
            for move in moves:
                try:
                    results.append(self._set_target_one(mt5, store, positions.get(move["ticket"]), move))
                except Exception as exc:  # noqa: BLE001 - the old target stays; one bad position must not block the others
                    store.journal.log("autopilot.target_set_failed", str(move["ticket"]),
                                      {"symbol": move.get("symbol"), "error": type(exc).__name__, "message": str(exc)[:160]})
                    results.append({"ticket": move["ticket"], "status": "failed"})
        except Refused:
            results += [{"ticket": m["ticket"], "status": "no_connection"} for m in moves[len(results):]]
        finally:
            mt5.shutdown()
        return results

    def _set_target_one(self, mt5, store, position, move) -> dict:
        ticket = move["ticket"]
        if position is None:
            return {"ticket": ticket, "status": "not_open"}
        long = getattr(position, "type", 0) == 0
        sl, old_tp = getattr(position, "sl", 0) or 0, getattr(position, "tp", 0) or 0
        if sl <= 0:
            return {"ticket": ticket, "status": "unprotected"}  # never touch a position that has no stop: the follow-up deals with it
        info, tick = mt5.symbol_info(position.symbol), mt5.symbol_info_tick(position.symbol)
        if info is None or tick is None:
            return {"ticket": ticket, "status": "no_quote"}
        new_tp = float(move["new_tp"])
        size = float(info.trade_tick_size)
        digits = int(getattr(info, "digits", 2))
        # a BUY target is measured from the bid and a SELL target from the ask: the broker's minimum distance, with a margin of a quarter
        # (the spread is NOT added: right after the entries the target sits one spread above the bid, and that is allowed)
        minimum = 1.25 * (getattr(info, "trade_stops_level", 0) or 0) * info.point
        if (long and new_tp < tick.bid + minimum) or (not long and new_tp > tick.ask - minimum):
            return {"ticket": ticket, "status": "too_close"}  # the price is at or past the target: the market close takes over
        if abs(new_tp - old_tp) < size / 2:
            return {"ticket": ticket, "status": "unchanged", "tp": old_tp}
        request = {"action": getattr(mt5, "TRADE_ACTION_SLTP", 2), "symbol": position.symbol, "position": ticket,
                   "sl": sl, "tp": round(round(new_tp / size) * size, digits), "magic": MAGIC}
        check = mt5.order_check(request)
        result = mt5.order_send(request) if check is not None and check.retcode == 0 else None
        if result is None or getattr(result, "retcode", None) not in (10008, 10009):
            reason = "check refused" if check is None or check.retcode != 0 else f"retcode {getattr(result, 'retcode', None)}"
            store.journal.log("autopilot.target_set_failed", str(ticket), {"symbol": position.symbol, "old_tp": old_tp,
                                                                         "new_tp": request["tp"], "reason": reason})
            return {"ticket": ticket, "status": "refused"}
        return {"ticket": ticket, "status": "set", "old_tp": old_tp, "new_tp": request["tp"]}

    def _move_one(self, mt5, store, position, move) -> dict:
        ticket = move["ticket"]
        if position is None:
            return {"ticket": ticket, "status": "not_open"}
        long = getattr(position, "type", 0) == 0
        old_sl, target = getattr(position, "sl", 0) or 0, getattr(position, "tp", 0) or 0
        if old_sl <= 0 or target <= 0:
            return {"ticket": ticket, "status": "unprotected"}  # the follow-up closes a position without protection
        info, tick = mt5.symbol_info(position.symbol), mt5.symbol_info_tick(position.symbol)
        if info is None or tick is None:
            return {"ticket": ticket, "status": "no_quote"}
        new_sl = float(move["new_sl"])
        # the broker keeps a minimum distance between the price and the stop: stay a margin outside it
        spread = max(tick.ask - tick.bid, 0.0)
        minimum = 1.5 * (getattr(info, "trade_stops_level", 0) or 0) * info.point + spread
        new_sl = min(new_sl, tick.bid - minimum) if long else max(new_sl, tick.ask + minimum)
        size = float(info.trade_tick_size)
        new_sl = round(round(new_sl / size) * size, int(getattr(info, "digits", 2)))
        if (long and new_sl <= old_sl) or (not long and new_sl >= old_sl):
            return {"ticket": ticket, "status": "not_tighter"}  # too close to the price, or already as tight: try again later
        request = {"action": getattr(mt5, "TRADE_ACTION_SLTP", 2), "symbol": position.symbol, "position": ticket,
                   "sl": new_sl, "tp": target, "magic": MAGIC}
        check = mt5.order_check(request)
        result = None
        if check is not None and check.retcode == 0:
            result = mt5.order_send(request)
        if result is None or getattr(result, "retcode", None) not in (10008, 10009):
            reason = "check refused" if check is None or check.retcode != 0 else f"retcode {getattr(result, 'retcode', None)}"
            store.journal.log("autopilot.stop_move_failed", str(ticket), {"symbol": position.symbol, "old_sl": old_sl, "new_sl": new_sl,
                                                                         "reason": reason})
            return {"ticket": ticket, "status": "refused"}
        store.journal.log("autopilot.stop_moved", str(ticket), {"symbol": position.symbol, "side": move.get("side"), "old_sl": old_sl,
                                                              "new_sl": new_sl, "peak_r": move.get("peak_r")})
        return {"ticket": ticket, "status": "moved", "old_sl": old_sl, "new_sl": new_sl}

    def _close(self, mt5, position) -> dict:
        info = mt5.symbol_info(position.symbol)
        tick = mt5.symbol_info_tick(position.symbol)
        if info is None or tick is None:
            return {"status": "no_quote"}
        long = getattr(position, "type", 0) == 0
        supported = getattr(info, "filling_mode", 0) or 0
        filling = mt5.ORDER_FILLING_FOK if supported & getattr(mt5, "SYMBOL_FILLING_FOK", 1) else mt5.ORDER_FILLING_IOC
        request = {"action": mt5.TRADE_ACTION_DEAL, "symbol": position.symbol, "volume": position.volume,
                   "type": mt5.ORDER_TYPE_SELL if long else mt5.ORDER_TYPE_BUY, "position": position.ticket,
                   "price": tick.bid if long else tick.ask, "deviation": 20, "magic": MAGIC,
                   "comment": "pilot close", "type_time": mt5.ORDER_TIME_GTC, "type_filling": filling}
        check = mt5.order_check(request)
        if check is None or check.retcode != 0:
            return {"status": "refused_by_broker_check"}
        result = mt5.order_send(request)
        return {"status": "sent", "retcode": getattr(result, "retcode", None)}

    def reconcile(self, store, *, now: datetime, offset_hours: float = 0.0) -> dict:
        """Follow the open orders: close what outlived its horizon or lost its protection, book what is closed."""
        rows = store.open_orders()
        if not rows:
            return {"checked": 0, "closed": 0}
        try:
            mt5, _ = self._connect()
        except RuntimeError as exc:
            return {"checked": len(rows), "closed": 0, "error": str(exc)[:200]}
        closed = 0
        try:
            positions = {getattr(p, "ticket", None): p for p in self._ours(mt5)}
            for row in rows:
                position = positions.get(row["position_ticket"])
                if position is not None:
                    opened = datetime.fromisoformat(row["opened_at"])
                    if not ((getattr(position, "sl", 0) or 0) > 0 and (getattr(position, "tp", 0) or 0) > 0):
                        self._close(mt5, position)
                        store.close_order(row["decision_id"], state="closed_unprotected", profit=None,
                                          reason="sans protection", now=now)
                        store.set_killed()
                        store.add_alert("position_unprotected", f"Position {row['position_ticket']} sans protection : fermée, "
                                        "arrêt des nouvelles entrées activé.")
                        store.journal.log("autopilot.position_unprotected", row["decision_id"],
                                          {"symbol": row["symbol"], "ticket": row["position_ticket"]})
                    elif row["max_age_seconds"] and (now - opened).total_seconds() > row["max_age_seconds"]:
                        self._close(mt5, position)  # the strategy's horizon, like its simulated twin
                    continue
                deals = mt5.history_deals_get(position=row["position_ticket"])
                if deals is None:
                    continue
                outs = [d for d in deals if getattr(d, "entry", None) in DEAL_OUT]
                if not outs:
                    if (now - datetime.fromisoformat(row["opened_at"])).total_seconds() > 600:
                        store.close_order(row["decision_id"], state="vanished", profit=None, reason="introuvable", now=now)
                        store.add_alert("order_vanished", f"Ordre {row['position_ticket']} introuvable chez le courtier.")
                    continue
                profit = sum((getattr(d, "profit", 0) or 0) + (getattr(d, "commission", 0) or 0) + (getattr(d, "swap", 0) or 0)
                             + (getattr(d, "fee", 0) or 0) for d in deals)
                reason = REASONS.get(getattr(outs[-1], "reason", None), "autre")
                if reason == "stop" and store.state_get(f"exit_moved:{row['position_ticket']}"):
                    reason = "stop suiveur"  # its stop had been moved by the management rules: a gain kept, not a plain stop
                store.close_order(row["decision_id"], state="closed", profit=round(profit, 2), reason=reason, now=now)
                store.journal.log("autopilot.order_closed", row["decision_id"],
                                  {"symbol": row["symbol"], "arm": row["arm"], "profit": round(profit, 2), "reason": reason})
                closed += 1
        finally:
            mt5.shutdown()
        return {"checked": len(rows), "closed": closed}

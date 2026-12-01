"""The grid engine of the pilot: simulated grids on the real bars, and the real demo grid, driven by the pilot loop.

The rules live in ``grid.py`` and are the same for both. Simulation: every closed one-minute bar is walked through the cycle
(no order, spread included). Real: the pilot reads the account every ten seconds, adds a position one step further, closes the
cycle as a whole, and keeps every position protected at the broker by one common emergency stop that is only ever tightened.
The direction of each cycle comes from the director's analysis (the "forced" variant), asked on demand and rate limited.
"""
from __future__ import annotations

import json
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from . import grid as G
from .autopilot import FAILURE_RATIONALES, consensus, get_config, get_mode, timeframe_for, trade_plan
from .autopilot_features import atr, features, is_synthetic, planned_trade, skill_pack
from .core import Action
from .models import Budget, run_model
from .prompts import build_inputs

ASSUMED_EQUITY = 10000.0  # the simulation's capital when the account has never been read
MEMBER_MAX_AGE_SECONDS = 36 * 3600
MARK_HORIZONS = (5, 15, 60)  # minutes after a director answer at which the price is noted (direction_marks)
QUOTE_RETRIES = 4  # a synthetic index ticks every second: "the quote moved" before sending is retried with a fresh quote


def grid_config(config: dict) -> dict:
    saved = config.get("grid") or {}
    return {**G.DEFAULT_GRID, **saved, "per_symbol": G.merged_per_symbol(saved.get("per_symbol"))}


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text)


class GridEngine:
    def __init__(self, pilot):
        self.pilot = pilot
        self.store = pilot.store
        self._last_sim: dict[str, datetime] = {}
        self._last_mark_pass: dict[str, datetime] = {}
        # The pilot loop and its fast lane both follow the open real cycles: one at a time, so a cycle is never closed twice.
        self._lock = threading.RLock()

    # ------------------------------------------------------------ small helpers
    def _get(self, key, default=None):
        raw = self.store.state_get(key)
        return json.loads(raw) if raw else default

    def _put(self, key, value) -> None:
        self.store.state_set(key, json.dumps(value, default=str) if value is not None else "")

    def _equity(self) -> float:
        account = self._get("autopilot_account") or {}
        return float(account.get("equity") or account.get("balance") or ASSUMED_EQUITY)

    def _log(self, kind, correlation, payload) -> None:
        self.store.journal.log(kind, correlation, payload)

    def tick(self) -> None:
        config = get_config(self.store)
        grid = grid_config(config)
        for symbol in grid["symbols"]:
            try:
                self._symbol(symbol, config, grid)
            except Exception as exc:  # noqa: BLE001 - the grid must never stop the pilot
                self._log("autopilot.error", f"grid:{symbol}", {"error": type(exc).__name__, "message": str(exc)[:200]})
        try:
            self.resolve_marks(grid["symbols"])
        except Exception as exc:  # noqa: BLE001 - a measure never stops the pilot either
            self._log("autopilot.error", "grid:marks", {"error": type(exc).__name__, "message": str(exc)[:200]})

    def _symbol(self, symbol, config, grid) -> None:
        grid = G.for_symbol(grid, symbol)  # this instrument's own lot, step and window, when it has them
        now = self.pilot.clock()
        sess = G.session(now, grid)
        if self.pilot.executor is not None and (grid["enabled"] or self._get(f"grid:real:{symbol}")):
            with self._lock:
                self._real(symbol, config, grid, sess, now)
        if grid["simulate"]:
            last = self._last_sim.get(symbol)
            if last is None or (now - last).total_seconds() >= 20:
                self._last_sim[symbol] = now
                self._sims(symbol, config, grid, now)

    def has_open_real(self) -> bool:
        return any(self._get(f"grid:real:{symbol}") for symbol in grid_config(get_config(self.store))["symbols"])

    def follow_open(self) -> int:
        """Fast lane, run between two passes of the pilot loop: look again at the REAL cycles that are open, nothing else.

        The pilot loop does a lot in one pass (account, positions, every grid, the range module, the analysis of every instrument), so
        an open cycle could go several seconds without being looked at. The close at gain is also placed at the broker as a target
        (see ``_ensure_target``); this lane is the second line, for what the broker cannot do (the end of the session, an
        announcement, the day loss, a target that was too close to be placed)."""
        if self.pilot.executor is None:
            return 0
        config = get_config(self.store)
        grid = grid_config(config)
        looked = 0
        for symbol in grid["symbols"]:
            if not self._get(f"grid:real:{symbol}"):
                continue
            own = G.for_symbol(grid, symbol)
            now = self.pilot.clock()
            try:
                with self._lock:
                    self._real(symbol, config, own, G.session(now, own), now)
                looked += 1
            except Exception as exc:  # noqa: BLE001 - the lane must never stop
                self._log("autopilot.error", f"grid-fast:{symbol}", {"error": type(exc).__name__, "message": str(exc)[:200]})
        return looked

    def _halted(self, when, grid, symbol, *, strict: bool) -> str | None:
        """A scheduled US announcement (gold only): the day it is forbidden, or the minutes before it."""
        if is_synthetic(symbol):
            return None
        calendar = self.pilot.calendar_loader()
        if calendar is None:
            return "US announcement calendar missing" if strict else None
        try:
            reason = calendar.halt_reason(when, strict=strict)
        except ValueError:
            return "US announcement calendar invalid" if strict else None
        if reason:
            return reason
        minutes = grid["announcement_minutes"]
        if minutes:
            for event in calendar.upcoming(when, 1):
                if event.at - when <= timedelta(minutes=minutes):
                    return f"annonce américaine dans moins de {minutes} minutes"
        return None

    # ------------------------------------------------------------ the director's direction, on demand
    def _fresh_direction(self, symbol, grid, now, used_at) -> dict | None:
        entry = self._get(f"grid:direction:{symbol}")
        if (entry and entry["action"] in ("BUY", "SELL") and (used_at is None or entry["at"] > used_at)
                and now - _parse(entry["at"]) <= timedelta(minutes=grid["direction_max_age_minutes"])):
            return entry
        return None

    def _ask_director(self, symbol, config, grid, now) -> dict | None:
        """Run the analysis now when the rate limits allow it, and publish its answer for every grid that waits for one."""
        recent = [h for h in (self._get(f"grid:analyses:{symbol}") or []) if now - _parse(h) < timedelta(hours=1)]
        if recent and now - _parse(recent[-1]) < timedelta(minutes=grid["analysis_min_gap_minutes"]):
            return None
        if len(recent) >= grid["max_analyses_per_hour"]:
            return None
        recent.append(now.isoformat())
        self._put(f"grid:analyses:{symbol}", recent)
        result = self._analysis(symbol, config, grid, now)
        entry = {"at": now.isoformat(), "action": result["action"] if result else "WAIT",
                 "votes": (result or {}).get("votes", {}), "reason": (result or {}).get("reason", "analysis unavailable")}
        self._put(f"grid:direction:{symbol}", entry)
        self._log("autopilot.grid_analysis", symbol, {"action": entry["action"], "votes": entry["votes"], "reason": entry["reason"][:160]})
        if result:
            self._mark(symbol, entry, now)
        return entry

    # ------------------------------------------------------------ what each answer of the director was worth (measure only)
    def _mark(self, symbol, entry, now) -> None:
        """Note the price at which the director answered; the prices 5, 15 and 60 minutes later come with ``resolve_marks``."""
        try:
            with self.pilot._lock:
                candles, _ = self.pilot.fetch(symbol, "M1", 5)
            seen = [c for c in candles if c.closed_at <= now]
            if not seen:
                return
            last = max(seen, key=lambda c: c.closed_at)
            if now - last.closed_at > timedelta(minutes=3):
                return  # the market is closed or the data is stale: there is no price to measure from
            mark_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"direction-mark|{symbol}|{entry['at']}"))
            self.store.record_direction_mark(mark_id=mark_id, symbol=symbol, at=entry["at"], action=entry["action"], votes=entry["votes"],
                                             entry_bar=last.closed_at.isoformat(), entry_mid=(last.bid + last.ask) / 2,
                                             entry_spread=max(last.ask - last.bid, 0.0))
        except Exception as exc:  # noqa: BLE001 - never in the way of the analysis
            self._log("autopilot.error", f"grid:{symbol}", {"error": type(exc).__name__, "message": str(exc)[:200]})

    def resolve_marks(self, symbols) -> int:
        """Fill in the prices 5, 15 and 60 minutes after each answer (the one-minute bar that closes that long after the bar the answer was
        given at). A mark is done when all three are known, or 70 minutes after its bar whatever is missing (market closed, gap)."""
        now = self.pilot.clock()
        filled = 0
        for symbol in symbols:
            pending = self.store.pending_direction_marks(symbol)
            if not pending:
                continue
            last = self._last_mark_pass.get(symbol)
            if last is not None and (now - last).total_seconds() < 20:
                continue
            self._last_mark_pass[symbol] = now
            with self.pilot._lock:
                candles, _ = self.pilot.fetch(symbol, "M1", 120)
            by_close = {c.closed_at: c for c in candles}
            ordered = sorted(candles, key=lambda c: c.closed_at)
            for mark in pending:
                entry_bar = _parse(mark["entry_bar"])
                updates = {}
                for horizon in MARK_HORIZONS:
                    if mark[f"mid{horizon}"] is not None:
                        continue
                    target = entry_bar + timedelta(minutes=horizon)
                    if now < target:
                        continue
                    bar = by_close.get(target) or next((c for c in ordered if target < c.closed_at <= target + timedelta(minutes=3)), None)
                    if bar is not None:
                        updates[f"mid{horizon}"] = (bar.bid + bar.ask) / 2
                known = {h: updates.get(f"mid{h}", mark[f"mid{h}"]) for h in MARK_HORIZONS}
                if all(v is not None for v in known.values()) or now >= entry_bar + timedelta(minutes=70):
                    updates["done"] = 1
                if updates:
                    self.store.update_direction_mark(mark["mark_id"], **updates)
                    filled += 1
        return filled

    def _analysis(self, symbol, config, grid, now) -> dict | None:
        """The 'forced' variant of the director: the analysts must choose BUY or SELL, and two that agree decide."""
        pilot = self.pilot
        setup = pilot.model_setup() if callable(pilot.model_setup) else pilot.model_setup
        if isinstance(setup, str) or setup is None:
            return None
        voters = ["graph", "quant"] + ([] if is_synthetic(symbol) else ["news"])
        estimate = getattr(setup.provider, "estimate_cost", None)
        if estimate is None or any(not setup.models.get(a) for a in voters):
            return None
        with pilot._lock:
            candles, _ = pilot.fetch(symbol, timeframe_for(config, symbol), int(config["bars"]))
        if len(candles) < 40:
            return None
        last = candles[-1]
        cycle_id = str(uuid.uuid4())
        closes = [c.close for c in candles]
        headlines = [{"headline": e["headline"], "source": e["source"], "status": e["status"], "relevance": e.get("relevance", "unclassified"),
                      "published_at": e["published_at"]} for e in self.store.news_as_of(last.closed_at)
                     if e.get("relevance") in ("medium", "high")][-10:]
        numeric = features(candles)
        value = atr(candles)
        planned = planned_trade({"stop_distance": grid["step_atr"] * value, "reward_multiple": 1.0, "horizon_bars": 1,
                                 "stop_basis": "grid_step"}, candles, None) if value else None
        upcoming = []
        if not is_synthetic(symbol):
            calendar = pilot.calendar_loader()
            if calendar is not None:
                upcoming = [{"kind": e.kind, "at_utc": e.at.isoformat()} for e in calendar.upcoming(last.closed_at, 3)]
        budget = Budget(setup.budget.daily_usd, setup.budget.experiment_usd, config["max_call_usd"])
        answers = {}
        for agent in voters:
            inputs = build_inputs(agent, cycle_id=cycle_id, symbol=symbol, observed_at=last.closed_at, closed_prices=closes,
                                  headlines=headlines)
            inputs["forced_direction"] = True
            inputs["features"] = numeric
            if planned:
                inputs["planned_trade"] = planned
            if agent == "news":
                inputs["scheduled_us_announcements"] = upcoming
            pack = skill_pack(agent, symbol, cycle_id, size=int(config["skill_pack_size"]),
                              **({"root": pilot.skills_root} if pilot.skills_root else {}))
            if pack["text"]:
                family = ("Instrument family: Deriv synthetic index (simulated, 24/7, no news channel)." if is_synthetic(symbol)
                          else "Instrument family: gold against the US dollar (XAUUSD).")
                inputs["method_notes"] = family + "\n\n" + pack["text"]
            report = run_model(self.store, setup.provider, agent=agent, model=setup.models[agent], snapshot=inputs, budget=budget,
                               projected_cost_usd=estimate(agent, inputs))
            if report.rationale not in FAILURE_RATIONALES:
                answers[agent] = report.action
        if len(answers) < 2:
            return {"action": "WAIT", "votes": {a: v.value for a, v in answers.items()}, "reason": "fewer than two answering analysts"}
        action, reason = consensus(answers)
        return {"action": action.value, "votes": {a: v.value for a, v in answers.items()}, "reason": reason}

    # ------------------------------------------------------------ simulation: one state machine per variant, one bar at a time
    @staticmethod
    def variants(grid: dict) -> list[tuple[str, float, bool]]:
        out = [(f"x{grid['step_atr']:g}", grid["step_atr"], False)]
        for step in grid["sim_steps"]:
            if f"x{step:g}" not in [name for name, _, _ in out]:
                out.append((f"x{step:g}", step, False))
        if grid["sim_coin"]:
            out.append(("coin", grid["step_atr"], True))
        return out

    def _sims(self, symbol, config, grid, now) -> None:
        per_unit = grid["value_per_unit"].get(symbol) or self._get(f"grid:vpu:{symbol}")
        if not per_unit and self.pilot.executor is not None:  # the broker knows the money per price unit: read it once and keep it
            try:
                with self.pilot._lock:
                    per_unit = self.pilot.executor.grid_view(symbol, self.pilot.offset_hours)["vpu"]
                self._put(f"grid:vpu:{symbol}", per_unit)
            except Exception:  # noqa: BLE001
                return
        if not per_unit:
            return
        try:
            with self.pilot._lock:
                bars, _ = self.pilot.fetch(symbol, "M1", 120)
                slow, _ = self.pilot.fetch(symbol, timeframe_for(config, symbol), 60)
        except Exception as exc:  # noqa: BLE001
            if "No live tick" in str(exc):  # a closed market is not an error
                return
            raise
        value = atr(slow)
        if not bars or not value:
            return
        grid = self._sim_view(grid)
        for name, step_atr, coin in self.variants(grid):
            self._sim_variant(symbol, config, grid, name, step_atr, coin, bars, value, per_unit, now)

    @staticmethod
    def _sim_view(grid: dict) -> dict:
        """The settings the simulations follow: the real grid's, except that no day target and no day loss stops a simulation (unless
        ``sim_day_limits`` asks for it). A simulation is a measurement: stopped for the day after a gain or a loss, it would hide the rest of the
        day. The cycle's own global stop stays, it is part of the method."""
        if grid.get("sim_day_limits"):
            return grid
        return {**grid, "day_target_pct": None, "day_target_usd": None, "max_day_loss_pct": 1.0}

    def _sim_variant(self, symbol, config, grid, name, step_atr, coin, bars, value, per_unit, now) -> None:
        key = f"grid:sim:{symbol}:{name}"
        state = self._get(key) or {"cycle": None, "last_bar": None, "used_at": None, "day": None}
        fresh = [b for b in bars if state["last_bar"] is None or b.closed_at.isoformat() > state["last_bar"]]
        if state["last_bar"] is None:
            fresh = fresh[-1:]  # a simulation starts from the latest bar, never from the past
        if not fresh:
            return
        if state["cycle"] and state["last_bar"] and fresh[0].closed_at - _parse(state["last_bar"]) > timedelta(minutes=5):
            self._log("autopilot.grid_sim_gap", f"{symbol}:{name}", {"since": state["last_bar"]})
            state["cycle"] = None  # bars were missed (pilot stopped): the cycle cannot be followed honestly
        equity = self._equity()
        for bar in fresh:
            sess = G.session(bar.closed_at, grid)
            state["day"] = G.day_state(state["day"], sess["date"], equity)
            halted = bool(self._halted(bar.closed_at, grid, symbol, strict=False))
            spread = max(bar.ask - bar.bid, 0.0)
            day_done = G.day_finished(state["day"], grid)
            if state["cycle"]:
                cycle = state["cycle"]
                decision = G.decide(cycle, grid, bid=bar.bid, ask=bar.ask, per_unit=per_unit, equity=equity,
                                    allow_new=sess["allow_new"] and not day_done, hold_ok=sess["hold_ok"], halted=halted,
                                    low_bid=bar.low, low_ask=bar.low + spread, high_bid=bar.high, high_ask=bar.high + spread)
                cycle["entries"] = [list(e) for e in cycle["entries"]] + [list(a) for a in decision["adds"]]
                if decision["close"]:
                    self._finish_sim(symbol, name, state, cycle, decision, bar.closed_at)
            elif sess["allow_new"] and not halted and not day_done:
                side = self._sim_direction(symbol, config, grid, state, bar, coin, last=bar is fresh[-1], now=now)
                if side:
                    price = bar.ask if side == "BUY" else bar.bid
                    state["cycle"] = G.new_cycle(side, step_atr * value, G.lot_for(state["day"]["equity0"], grid),
                                                 state["day"]["equity0"], price, bar.closed_at, id=str(uuid.uuid4()), variant=name)
                    if grid["open_mode"] == "all":  # the N positions open together, at the same price
                        state["cycle"]["entries"] = [[price, state["cycle"]["lot"]] for _ in range(grid["positions"])]
            state["last_bar"] = bar.closed_at.isoformat()
        self._put(key, state)

    def _sim_direction(self, symbol, config, grid, state, bar, coin, *, last, now) -> str | None:
        if coin:
            return "BUY" if int(sha256(f"{symbol}:{bar.closed_at.isoformat()}".encode()).hexdigest(), 16) % 2 else "SELL"
        entry = self._fresh_direction(symbol, grid, bar.closed_at, state["used_at"])
        if entry is None and last:
            self._ask_director(symbol, config, grid, now)
            entry = self._fresh_direction(symbol, grid, bar.closed_at, state["used_at"])
        if entry is None:
            return None
        state["used_at"] = entry["at"]
        return entry["action"]

    def _finish_sim(self, symbol, name, state, cycle, decision, ended) -> None:
        pnl = decision["total"]
        self.store.record_grid_cycle(cycle_id=cycle["id"], kind="sim", variant=name, symbol=symbol, started_at=cycle["started_at"],
                                     ended_at=ended.isoformat(), side=cycle["side"], positions=len(cycle["entries"]), step=cycle["step"],
                                     lot=cycle["lot"], equity0=cycle["equity0"], pnl=pnl, reason=decision["close"])
        day = state["day"]
        day["realised"] += pnl
        day["cycles"] += 1
        day["done"] = G.day_finished(day, self._sim_view(grid_config(get_config(self.store))))
        state["cycle"] = None

    # ------------------------------------------------------------ the real demo grid
    def _real(self, symbol, config, grid, sess, now) -> None:
        pilot, store = self.pilot, self.store
        key = f"grid:real:{symbol}"
        state = self._get(key)
        mode_ok = bool(grid["enabled"])  # the grid has its own switch: it does not depend on the automatic orders of the other methods
        if state is None and not (mode_ok and sess["allow_new"]):
            return
        if state is not None and state.get("retry_at") and now.isoformat() < state["retry_at"]:
            return
        try:
            with pilot._lock:
                view = pilot.executor.grid_view(symbol, pilot.offset_hours)
        except Exception:  # noqa: BLE001 - market closed or terminal unavailable: look again next time
            return
        equity, per_unit = view["equity"], view["vpu"]
        day = G.day_state(self._get(f"grid:day:real:{symbol}"), sess["date"], equity)
        halt = self._halted(now, grid, symbol, strict=True)
        if state is not None:
            self._follow_real(symbol, config, grid, sess, now, state, view, day, halt, mode_ok)
        elif not store.killed(for_grid=True) and not halt and G.day_finished(day, grid) is None:
            self._start_real(symbol, config, grid, now, view, day)
        self._put(f"grid:day:real:{symbol}", day)

    def _members(self, state, view):
        mine = {o["position_ticket"] for o in self.store.open_orders() if o.get("basket_id") == state["id"]}
        return [p for p in view["positions"] if p["ticket"] in mine], mine

    def _follow_real(self, symbol, config, grid, sess, now, state, view, day, halt, mode_ok) -> None:
        store, pilot = self.store, self.pilot
        live, booked = self._members(state, view)
        request = self._get("grid:close_request")
        # The operator asked, with the button, to close the open cycles now. Every instrument's cycle answers the same request once
        # (a request older than the cycle is not for it), so that two grids are both closed, not only the first one looked at.
        if (request and live and request.get("at", "") >= state["started_at"]
                and request.get("at", "") > (self._get(f"grid:close_done:{symbol}") or "")):
            self._put(f"grid:close_done:{symbol}", request["at"])
            self._close_real(symbol, state, live, "fermé à la main", round(sum(p["profit"] for p in live), 2))
            if not any(o.get("basket_id") == state["id"] for o in store.open_orders()):
                self._finish_real(symbol, grid, state, day, now)
            return
        if not live:
            if booked:  # closed at the broker but not booked yet: book them now, then finish
                pilot.reconcile_orders()
                _, booked = self._members(state, view)
            if not booked:
                self._finish_real(symbol, grid, state, day, now)
            return
        if state.get("tp") and len([t for t in booked if t]) > len(live):
            # Some members were closed at the broker (the common target or stop was reached) while others are still open: the cycle is
            # one unit, so what is left closes now, at the market, instead of going on without the positions that made it.
            pilot.reconcile_orders()
            reasons = store.basket_reasons(state["id"])
            label = "reste du cycle (objectif du courtier)" if "objectif" in reasons else "reste du cycle (fermé chez le courtier)"
            self._close_real(symbol, state, live, label, round(sum(p["profit"] for p in live), 2))
            if not any(o.get("basket_id") == state["id"] for o in store.open_orders()):
                self._finish_real(symbol, grid, state, day, now)
            return
        entries = [(p["price_open"], p["volume"]) for p in sorted(live, key=lambda p: p["time"])]
        cycle = {"side": state["side"], "step": state["step"], "lot": state["lot"], "equity0": state["equity0"], "entries": entries}
        floating_now = round(sum(p["profit"] for p in live), 2)
        day_stop = G.day_finished(day, grid, floating_now) == "perte du jour"
        allow_new = mode_ok and sess["allow_new"] and not store.killed(for_grid=True) and G.day_finished(day, grid, floating_now) is None
        decision = G.decide(cycle, grid, bid=view["bid"], ask=view["ask"], per_unit=view["vpu"], equity=view["equity"],
                            allow_new=allow_new, hold_ok=sess["hold_ok"], halted=bool(halt), max_adds=1)
        reason = decision["close"]
        if reason == "objectif du cycle" and floating_now < G.min_gain_money(grid, state["equity0"]):
            reason = None  # the real result, with commission and swap, is below the minimum
        if reason is None and floating_now <= -grid["stop_global_pct"] * state["equity0"]:
            reason = "stop global"
        if reason is None and day_stop:
            reason = "perte du jour"
        if reason:
            self._close_real(symbol, state, live, reason, floating_now)
            if not any(o.get("basket_id") == state["id"] for o in store.open_orders()):  # booked at once: the cycle is over
                self._finish_real(symbol, grid, state, day, now)
        elif allow_new and grid["open_mode"] == "all" and len(live) < grid["positions"] and state["sent"] == len(live):
            self._add_real(symbol, config, grid, now, state, view, live, halt)  # complete the cycle asked for, without waiting for a step
        elif decision["adds"] and allow_new:
            self._add_real(symbol, config, grid, now, state, view, live, halt)
        else:
            self._ensure_target(symbol, state, grid, now, live=live, view=view)

    def _start_real(self, symbol, config, grid, now, view, day) -> None:
        store, pilot = self.store, self.pilot
        mode_ok = bool(grid["enabled"])
        sess = G.session(now, grid)
        if not (mode_ok and sess["allow_new"]) or any(o["symbol"] == symbol and o.get("basket_id") for o in store.open_orders()):
            return  # another grid cycle is still open on this instrument (single orders are independent and do not matter here)
        if not G.real_lot_ready(grid):
            # No fixed lot for this instrument: the real grid does not open a cycle here (the simulations go on). Said once an hour.
            said = self._get(f"grid:lot_required:{symbol}")
            if not said or now - _parse(said) >= timedelta(hours=1):
                self._put(f"grid:lot_required:{symbol}", now.isoformat())
                self._log("autopilot.grid_lot_required", symbol, {"symbol": symbol, "hint": "set a fixed lot for this instrument (or grid.real_lot_from_capital)"})
            return
        backoff = self._get(f"grid:backoff:{symbol}")
        if backoff and now.isoformat() < backoff:
            return
        used_key = f"grid:used:real:{symbol}"
        entry = self._fresh_direction(symbol, grid, now, self._get(used_key))
        if entry is None:
            self._ask_director(symbol, config, grid, now)
            entry = self._fresh_direction(symbol, grid, now, self._get(used_key))
        if entry is None:
            return
        with pilot._lock:
            slow, _ = pilot.fetch(symbol, timeframe_for(config, symbol), 60)
        value = atr(slow)
        if not value:
            return
        lot = max(G.lot_for(view["equity"], grid), view["volume_min"])
        step_size = view["volume_step"] or 0.01
        lot = round(round(lot / step_size) * step_size, 2)
        cycle_id = str(uuid.uuid4())
        state = {"id": cycle_id, "symbol": symbol, "side": entry["action"], "step": round(grid["step_atr"] * value, 5), "lot": lot,
                 "equity0": view["equity"], "started_at": now.isoformat(), "sent": 0, "closing": None, "retry_at": None,
                 "direction": {"at": entry["at"], "votes": entry["votes"]}}
        self._put(f"grid:real:{symbol}", state)
        store.state_set(f"basket:{cycle_id}", json.dumps({"symbol": symbol, "grid": True, "side": state["side"],
                                                          "positions": grid["positions"], "at": now.isoformat()}))
        self._put(used_key, entry["at"])
        if not self._send_member(symbol, config, grid, now, state, view, [], None):
            if state["sent"] == 0:
                self._put(f"grid:real:{symbol}", None)  # nothing opened: the cycle never existed
                self._put(f"grid:backoff:{symbol}", (now + timedelta(seconds=60)).isoformat())
            return
        if grid["open_mode"] == "all":  # the other positions of the cycle, one after the other, right away
            for _ in range(grid["positions"] - 1):
                try:
                    with pilot._lock:
                        view = pilot.executor.grid_view(symbol, pilot.offset_hours)
                except Exception:  # noqa: BLE001
                    break
                live, _ = self._members(state, view)
                if not self._send_member(symbol, config, grid, now, state, view, live, None):
                    break  # a refusal leaves a smaller cycle, which then works like a progressive one
        self._log("autopilot.grid_started", cycle_id, {"symbol": symbol, "side": state["side"], "step": state["step"], "lot": lot,
                                                       "positions": state["sent"], "votes": entry["votes"]})
        self._ensure_target(symbol, state, grid, now)

    def _add_real(self, symbol, config, grid, now, state, view, live, halt) -> None:
        if self._send_member(symbol, config, grid, now, state, view, live, halt):
            self._log("autopilot.grid_added", state["id"], {"symbol": symbol, "positions": state["sent"]})
            self._ensure_target(symbol, state, grid, now)

    def _send_member(self, symbol, config, grid, now, state, view, live, halt) -> bool:
        """Open the next position of the cycle with the cycle's own limits, then tighten every position's emergency stop."""
        pilot, store = self.pilot, self.store
        side = state["side"]
        limits = pilot.limits_provider()
        # the grid's own risk cap, counted apart from the single orders' cap (see grid.open_risk_cap)
        limits = replace(limits, max_daily_loss=grid["max_day_loss_pct"], max_open_risk=G.open_risk_cap(grid))
        basket = {"id": state["id"], "n": grid["positions"], "tickets": [p["ticket"] for p in live], "member_lot": state["lot"]}
        report = {}
        for attempt in range(QUOTE_RETRIES + 1):
            if attempt:  # the quote moved before the order left: look at the market again and ask again, with a new decision of its own
                try:
                    with pilot._lock:
                        view = pilot.executor.grid_view(symbol, pilot.offset_hours)
                except Exception:  # noqa: BLE001
                    break
            price = view["ask"] if side == "BUY" else view["bid"]
            entries = [(p["price_open"], p["volume"]) for p in live] + [(price, state["lot"])]
            stop_money = grid["stop_global_pct"] * state["equity0"]
            distance = G.safe_distance(price, abs(price - G.emergency_stop(side, entries, view["vpu"], stop_money)))
            plan = {"stop_distance": distance, "reward_multiple": G.far_reward(price, distance), "horizon_bars": 1,
                    "max_age_seconds": MEMBER_MAX_AGE_SECONDS}
            member = str(uuid.uuid5(uuid.UUID(state["id"]), f"grid-{state['sent']}" + (f"-retry{attempt}" if attempt else "")))
            with pilot._lock:
                report = pilot.executor.send(store, decision_id=member, symbol=symbol, side=side, arm="grid:director", plan=plan,
                                             limits=limits, risk=pilot.risk_provider(), ai_spend=store.costs()["total_usd"],
                                             offset_hours=pilot.offset_hours, now=now, halt=halt,
                                             rationale=f"grid cycle, position {state['sent'] + 1}", basket=basket)
            if report.get("state") == "open" or "quote moved" not in str(report.get("message", "")):
                break
        if report.get("state") != "open":
            state["retry_at"] = (now + timedelta(seconds=30)).isoformat()
            self._put(f"grid:real:{symbol}", state)
            self._log("autopilot.grid_refused", state["id"], {"symbol": symbol, "code": report.get("code") or report.get("state"),
                                                              "positions": state["sent"]})
            return False
        state["sent"] += 1
        state["retry_at"] = None
        self._put(f"grid:real:{symbol}", state)
        self._tighten(symbol, state, grid)
        return True

    def _tighten(self, symbol, state, grid) -> None:
        """One common emergency stop for every position, from the real fills: it can only come closer."""
        pilot = self.pilot
        try:
            with pilot._lock:
                view = pilot.executor.grid_view(symbol, pilot.offset_hours)
            live, _ = self._members(state, view)
            if not live:
                return
            stop = G.emergency_stop(state["side"], [(p["price_open"], p["volume"]) for p in live], view["vpu"],
                                    grid["stop_global_pct"] * state["equity0"])
            if state["side"] == "BUY":  # never below half of the lowest entry (a stop under zero is refused by the broker)
                stop = max(stop, (1 - G.SAFE_SHARE) * min(p["price_open"] for p in live))
            moves = [{"ticket": p["ticket"], "symbol": symbol, "side": state["side"], "new_sl": round(stop, view["digits"]), "peak_r": None}
                     for p in live]
            with pilot._lock:
                pilot.executor.move_stops(self.store, moves)
        except Exception as exc:  # noqa: BLE001 - the positions keep the stop they were opened with
            self._log("autopilot.error", f"grid:{symbol}", {"error": type(exc).__name__, "message": str(exc)[:200]})

    def _ensure_target(self, symbol, state, grid, now, *, live=None, view=None) -> None:
        """Once the cycle may close at gain, put ONE common target on every position at the broker.

        The gain of the cycle is reached the moment the price touches it, and gold or a spike index can stay there for a second only:
        the broker closes at that speed, the pilot (a look every few seconds) cannot. The price is the one where all the open positions
        together gain the minimum gain; it moves when a position is added. A target too close to the quote is not placed (the pilot's own
        close at the market takes over), and is tried again at the next look."""
        pilot = self.pilot
        try:
            executor = pilot.executor
            if not hasattr(executor, "set_targets"):
                return
            if view is None or live is None:
                with pilot._lock:
                    view = executor.grid_view(symbol, pilot.offset_hours)
                live, _ = self._members(state, view)
            if len(live) < grid["close_min_positions"] or not live:
                return
            previous = state.get("tp") or {}
            attempted = _parse(previous["at"]) if previous.get("at") else None
            if previous.get("n") == len(live) and (previous.get("ok") or (attempted and (now - attempted).total_seconds() < 3)):
                return  # this many positions already carry their target, or it was tried a moment ago
            gain = G.min_gain_money(grid, state["equity0"])
            tick = view.get("tick_size") or 10 ** -int(view.get("digits", 2))
            price = G.target_price(state["side"], [(p["price_open"], p["volume"]) for p in live], view["vpu"], gain, tick)
            if price is None or price <= 0:
                return
            moves = [{"ticket": p["ticket"], "symbol": symbol, "side": state["side"], "new_tp": price} for p in live]
            with pilot._lock:
                results = executor.set_targets(self.store, moves)
            counts: dict[str, int] = {}
            for item in results:
                counts[item.get("status", "?")] = counts.get(item.get("status", "?"), 0) + 1
            ok = all(item.get("status") in ("set", "unchanged") for item in results) and len(results) == len(live)
            state["tp"] = {"n": len(live), "price": round(price, int(view.get("digits", 2))), "ok": ok, "at": now.isoformat(), "counts": counts}
            self._put(f"grid:real:{symbol}", state)
            if ok or counts != previous.get("counts"):  # a refusal repeated at every look would flood the journal: say it once
                self._log("autopilot.grid_target", state["id"], {"symbol": symbol, "price": state["tp"]["price"], "positions": len(live),
                                                                 "gain": round(gain, 2), "results": counts})
        except Exception as exc:  # noqa: BLE001 - the positions keep the target they have; the pilot's close at the market still works
            self._log("autopilot.error", f"grid:{symbol}", {"error": type(exc).__name__, "message": str(exc)[:200]})

    def _close_real(self, symbol, state, live, reason, floating_now) -> None:
        pilot = self.pilot
        with pilot._lock:
            result = pilot.executor.close_tickets(self.store, [p["ticket"] for p in live], reason=f"grid {reason}")
        state["closing"] = reason
        self._put(f"grid:real:{symbol}", state)
        self._log("autopilot.grid_close", state["id"], {"symbol": symbol, "reason": reason, "positions": len(live),
                                                        "floating": floating_now, "result": result.get("status")})
        pilot.reconcile_orders()  # books the closed positions with their results right away

    def _finish_real(self, symbol, grid, state, day, now) -> None:
        pnl = self.store.basket_realised(state["id"])
        reason = state.get("closing")
        if not reason:  # closed by the broker itself: the target of the cycle, or the common emergency stop
            reason = "objectif du courtier" if "objectif" in self.store.basket_reasons(state["id"]) else "stop du courtier"
        self.store.record_grid_cycle(cycle_id=state["id"], kind="real", variant="real", symbol=symbol, started_at=state["started_at"],
                                     ended_at=now.isoformat(), side=state["side"], positions=state["sent"], step=state["step"],
                                     lot=state["lot"], equity0=state["equity0"], pnl=pnl, reason=reason,
                                     detail={"direction": state.get("direction")})
        day["realised"] += pnl
        day["cycles"] += 1
        day["done"] = G.day_finished(day, grid)
        self._put(f"grid:real:{symbol}", None)
        self._log("autopilot.grid_cycle_closed", state["id"], {"symbol": symbol, "pnl": round(pnl, 2), "reason": reason,
                                                               "positions": state["sent"], "day_realised": round(day["realised"], 2)})
        if day["done"]:
            self._log("autopilot.grid_day_done", symbol, {"reason": day["done"], "realised": round(day["realised"], 2),
                                                          "cycles": day["cycles"]})


def direction_summary(store, symbol: str, *, limit: int = 3000) -> dict:
    """What the director's answers on one instrument were worth: per answer (BUY, SELL, WAIT) and per horizon, how many prices are known, the
    mean move of the mid price in the direction answered (for WAIT: the mean move up) in price units, and the share of answers that went
    the right way. The entry spread is given too: a direction pays it once, in and out."""
    marks = store.direction_marks(symbol, limit=limit)
    out: dict = {}
    for action in ("BUY", "SELL", "WAIT"):
        rows = [m for m in marks if m["action"] == action]
        if not rows:
            continue
        item = {"n": len(rows), "mean_spread": round(sum(m["entry_spread"] for m in rows) / len(rows), 4), "horizons": {}}
        for horizon in MARK_HORIZONS:
            moves = []
            for m in rows:
                price = m[f"mid{horizon}"]
                if price is None:
                    continue
                move = price - m["entry_mid"]
                moves.append(-move if action == "SELL" else move)
            item["horizons"][str(horizon)] = {
                "n": len(moves), "mean_move": round(sum(moves) / len(moves), 4) if moves else None,
                "right": round(sum(1 for v in moves if v > 0) / len(moves), 3) if moves and action != "WAIT" else None}
        out[action] = item
    return out


def grid_status(store, config: dict) -> dict:
    """What the interface shows about the grid: settings that matter, the real cycle, today's record, the simulated grids."""
    grid = grid_config(config)
    out = {"enabled": grid["enabled"], "simulate": grid["simulate"], "symbols": grid["symbols"], "real": {}, "day": {}, "sim": {},
           # instruments of the grid that open no REAL cycle because they have no fixed lot (their simulations still run)
           "needs_lot": [name for name in grid["symbols"] if not G.real_lot_ready(G.for_symbol(grid, name))],
           "direction": {name: summary for name in grid["symbols"] if (summary := direction_summary(store, name))}}
    for symbol in grid["symbols"]:
        raw = store.state_get(f"grid:real:{symbol}")
        if raw:
            state = json.loads(raw)
            out["real"][symbol] = {k: state.get(k) for k in ("id", "side", "step", "lot", "started_at", "sent", "closing", "direction")}
            own = G.for_symbol(grid, symbol)
            entries = [o["entry"] for o in sorted(store.open_orders(), key=lambda o: o["opened_at"])
                       if o.get("basket_id") == state.get("id") and o.get("entry")]
            out["real"][symbol]["max_positions"] = own["positions"]
            if entries and state.get("sent", 0) < own["positions"]:  # where the next position of a progressive cycle opens
                out["real"][symbol]["next_level"] = round(entries[-1] - state["step"] if state["side"] == "BUY" else entries[-1] + state["step"], 5)
        day = store.state_get(f"grid:day:real:{symbol}")
        if day:
            out["day"][symbol] = json.loads(day)
        for name, _, _ in GridEngine.variants(G.for_symbol(grid, symbol)):
            sim = store.state_get(f"grid:sim:{symbol}:{name}")
            if sim:
                state = json.loads(sim)
                cycle = state.get("cycle")
                out["sim"].setdefault(symbol, {})[name] = {"open": bool(cycle), "positions": len(cycle["entries"]) if cycle else 0,
                                                           "day": state.get("day")}
    return out

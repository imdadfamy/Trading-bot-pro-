"""The range module of the pilot: Asian-session range scalping on gold and Wall Street 30, SIMULATED on the real bars.

The rules live in ``range_scalp.py`` (they are also what the offline replay runs). This engine only feeds them: it reads the closed M5
bars, takes the executable quote of the one-minute bar that closes with the confirming M5 bar, follows each simulated trade through the
one-minute bars (stop first when stop and objective share a bar) and journals every accepted or refused signal. It never sends an
order and never touches the real positions or the grid.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

from . import range_scalp as R
from .autopilot import get_config

ASSUMED_EQUITY = 10000.0
FRESH_SECONDS = 150     # a confirmation older than this is not entered: the pilot was stopped or late
MIN_GAP_SECONDS = 20
MAX_FOLLOW_MINUTES = 80  # the one-minute bars fetched cover 90 minutes: a trade older than this can no longer be followed
NAMESPACE = uuid.UUID("5d2b0e0e-7c1f-4b52-9a57-0f6a1b1d7a10")
STATUS_LABELS = {"cancelled": "annulé", "discarded": "écarté", "refused": "refusé", "accepted": "accepté"}


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text)


def to_bar(candle) -> R.Bar:
    return R.Bar(candle.opened_at, candle.closed_at, candle.open, candle.high, candle.low, candle.close, max(candle.ask - candle.bid, 0.0))


def to_point(candle) -> tuple:
    spread = max(candle.ask - candle.bid, 0.0)
    return (candle.closed_at, candle.low, candle.high, candle.low + spread, candle.high + spread, candle.close, candle.close + spread)


def stream_key(symbol: str, scenario: str, variant: str) -> str:
    return f"range:{symbol}:{scenario}:{variant}"


def streams_for(spec: dict, config: dict) -> list[tuple[str, str]]:
    variants = ["on", "off"] if config["twins"] else ["on"]
    return [(scenario, variant) for scenario in spec["scenarios"] for variant in variants]


class RangeEngine:
    def __init__(self, pilot):
        self.pilot = pilot
        self.store = pilot.store
        self._last = None

    # ------------------------------------------------------------------ helpers
    def _get(self, key, default=None):
        raw = self.store.state_get(key)
        return json.loads(raw) if raw else default

    def _put(self, key, value) -> None:
        self.store.state_set(key, json.dumps(value, default=str) if value is not None else "")

    def _equity(self) -> float:
        account = self._get("autopilot_account") or {}
        return float(account.get("equity") or account.get("balance") or ASSUMED_EQUITY)

    def _halted(self, when, minutes, symbol) -> str | None:
        """A scheduled US announcement (it moves gold and the Dow alike): the day it is forbidden, or the minutes before it."""
        calendar = self.pilot.calendar_loader()
        if calendar is None:
            return None
        try:
            reason = calendar.halt_reason(when, strict=False)
        except ValueError:
            return None
        if reason:
            return reason
        if minutes:
            for event in calendar.upcoming(when, 1):
                if event.at - when <= timedelta(minutes=minutes):
                    return f"annonce américaine dans moins de {minutes} minutes"
        return None

    def _signal(self, at, symbol, scenario, variant, kind, reason, detail=None) -> None:
        self.store.record_range_signal(at=at.isoformat() if hasattr(at, "isoformat") else str(at), symbol=symbol, scenario=scenario,
                                       variant=variant, status=STATUS_LABELS.get(kind, kind), reason=reason, detail=detail)

    # ------------------------------------------------------------------ the pass
    def tick(self) -> None:
        config = get_config(self.store)
        rc = R.range_config(config.get("range"))
        if not rc["simulate"]:
            return
        now = self.pilot.clock()
        if self._last is not None and (now - self._last).total_seconds() < MIN_GAP_SECONDS:
            return
        self._last = now
        passed = {}
        for symbol in rc["symbols"]:
            try:
                passed[symbol] = self._symbol(symbol, rc, now) or "ok"
            except Exception as exc:  # noqa: BLE001 - the simulation must never stop the pilot
                passed[symbol] = f"erreur : {type(exc).__name__}"
                self.store.journal.log("autopilot.error", f"range:{symbol}", {"error": type(exc).__name__, "message": str(exc)[:200]})
        self._put("range:last_pass", {"at": now.isoformat(), "symbols": passed})  # proof that the module is alive, and why it did nothing

    def _near_window(self, now, spec) -> bool:
        start = min(spec["signal_window"][0], (spec.get("range_hours") or spec["signal_window"])[0]) * 60 - 90
        end = spec["signal_window"][1] * 60 + 10
        return (R.minutes_of_day(now) - start) % 1440 <= end - start

    def needs_awake(self, now) -> bool:
        """The computer must not sleep around the Asian session (or while a simulated trade is open): a sleeping pilot loses the signals."""
        rc = R.range_config(get_config(self.store).get("range"))
        if not rc["simulate"]:
            return False
        for symbol in rc["symbols"]:
            spec = R.symbol_spec(rc, symbol)
            if self._near_window(now, spec) or any(self._get(stream_key(symbol, *s)) and (self._get(stream_key(symbol, *s)) or {}).get("trade")
                                                   for s in streams_for(spec, rc)):
                return True
        return False

    def _medians(self, symbol, now):
        saved = self._get(f"range:slots:{symbol}")
        if saved and saved["day"] == now.date().isoformat():
            return {int(k): v for k, v in saved["medians"].items()}
        retry = self._get(f"range:slots_retry:{symbol}")
        if retry and now < _parse(retry):
            return None
        try:
            with self.pilot._lock:
                candles, _ = self.pilot.fetch(symbol, "M5", 20000)
        except Exception as exc:  # noqa: BLE001
            if "No live tick" not in str(exc):
                self.store.journal.log("autopilot.error", f"range:{symbol}", {"error": type(exc).__name__, "message": str(exc)[:200]})
            self._put(f"range:slots_retry:{symbol}", (now + timedelta(minutes=5)).isoformat())
            return None
        medians = R.slot_medians([to_bar(c) for c in candles])
        if not medians:
            self._put(f"range:slots_retry:{symbol}", (now + timedelta(minutes=5)).isoformat())
            return None
        self._put(f"range:slots:{symbol}", {"day": now.date().isoformat(), "medians": medians, "bars": len(candles)})
        return medians

    def _symbol(self, symbol, rc, now) -> None:
        spec = R.symbol_spec(rc, symbol)
        streams = streams_for(spec, rc)
        states = {s: self._get(stream_key(symbol, *s)) or {"sm": R.new_state(), "last_bar": None, "trade": None, "cool_after": None}
                  for s in streams}
        holding = any(st["trade"] for st in states.values())
        if not holding and not self._near_window(now, spec):
            return "hors fenêtre"
        medians = self._medians(symbol, now)
        if medians is None:
            return "historique des heures indisponible (nouvel essai dans 5 min)"
        try:
            with self.pilot._lock:
                bars5, _ = self.pilot.fetch(symbol, "M5", 400)
                bars1, _ = self.pilot.fetch(symbol, "M1", 90)
        except Exception as exc:  # noqa: BLE001
            if "No live tick" in str(exc):  # a closed market is not an error
                return "marché fermé"
            raise
        if len(bars5) < 40 or not bars1:
            return "pas assez de bougies"
        history = [to_bar(c) for c in bars5]
        for (scenario, variant), st in states.items():
            self._stream(symbol, spec, rc, scenario, variant, st, history, bars1, medians, now)
            self._put(stream_key(symbol, scenario, variant), st)
        return "ok"

    def _stream(self, symbol, spec, rc, scenario, variant, st, bars, bars1, medians, now) -> None:
        if st["trade"]:
            self._follow(symbol, spec, rc, scenario, variant, st, bars1)
        last = _parse(st["last_bar"]) if st["last_bar"] else None
        cool = _parse(st["cool_after"]) if st["cool_after"] else None
        today = now.date()
        for i, bar in enumerate(bars):
            if (last is not None and bar.close_t <= last) or (last is None and bar.close_t.date() != today):
                continue
            if st["trade"] or (cool is not None and bar.close_t <= cool):
                st["last_bar"] = bar.close_t.isoformat()  # a trade is being followed: the bars go by without a new setup
                continue
            signal, events = R.feed(st["sm"], spec, scenario, bars, i, medians, variant == "on")
            for event in events:
                self._signal(bar.close_t, symbol, scenario, variant, event["kind"], event["reason"], event.get("signal"))
            if signal:
                self._enter(symbol, spec, rc, scenario, variant, st, signal, bars, i, bars1, now)
            st["last_bar"] = bar.close_t.isoformat()

    def _enter(self, symbol, spec, rc, scenario, variant, st, signal, bars, i, bars1, now) -> None:
        bar = bars[i]

        def refuse(reason, extra=None):
            self._signal(bar.close_t, symbol, scenario, variant, "refused", reason, {"signal": signal, **(extra or {})})

        if (now - bar.close_t).total_seconds() > FRESH_SECONDS:
            return refuse("confirmation trop ancienne (pilote arrêté ou en retard)")
        quote = bars1[-1]
        if quote.closed_at < bar.close_t:
            return refuse("aucune cotation après la confirmation")
        halt = self._halted(now, rc["announcement_minutes"], symbol)
        if halt:
            return refuse(f"veille économique : {halt}")
        value = R.atr(bars, i)
        if not value:
            return refuse("ATR indisponible")
        plan = R.plan_entry(signal, spec, rc, bid=quote.bid, ask=quote.ask, atr_value=value, equity=self._equity(),
                            realised=st["sm"]["realised"], symbol=symbol)
        if not plan["ok"]:
            return refuse(plan["reason"], {"plan": plan})
        st["sm"]["taken"] += 1
        trade_id = str(uuid.uuid5(NAMESPACE, f"{symbol}:{scenario}:{variant}:{signal['bar_close']}:{signal['side']}"))
        st["trade"] = {"id": trade_id, "rank": st["sm"]["taken"], "signal_at": signal["bar_close"], "entered_at": quote.closed_at.isoformat(),
                       "session_date": bar.close_t.date().isoformat(), "scenario": scenario, "signal": signal,
                       **{k: plan[k] for k in ("side", "entry", "stop", "target", "lot", "risk", "reward", "spread", "net_rr")}}
        self._signal(bar.close_t, symbol, scenario, variant, "accepted", f"{signal['side']} au {'milieu' if scenario == 'return' else 'ratio fixe'}",
                     {"signal": signal, "plan": plan})

    def _follow(self, symbol, spec, rc, scenario, variant, st, bars1) -> None:
        trade = st["trade"]
        runtime = dict(trade)
        entered = _parse(trade["entered_at"])
        runtime["entered_at"] = entered
        if trade.get("walked_to"):
            runtime["walked_to"] = _parse(trade["walked_to"])
        points = [to_point(c) for c in bars1 if c.closed_at > entered]
        result = R.walk(runtime, points, deadline=entered + timedelta(minutes=spec["max_minutes"]),
                        hard_end=R.session_end(entered, spec), slip=float(rc["slippage"].get(symbol, 0.0)))
        trade.update(mfe=runtime.get("mfe", 0.0), mae=runtime.get("mae", 0.0))
        if runtime.get("walked_to"):
            trade["walked_to"] = runtime["walked_to"].isoformat()
        if result is None and points and (self.pilot.clock() - entered) > timedelta(minutes=MAX_FOLLOW_MINUTES):
            last = points[-1]
            side_buy = trade["side"] == "BUY"
            result = {"exit": last[5] if side_buy else last[6], "at": last[0], "reason": "données manquantes (pilote arrêté)"}
        elif result is None and not points and (self.pilot.clock() - entered) > timedelta(minutes=MAX_FOLLOW_MINUTES):
            result = {"exit": trade["entry"], "at": self.pilot.clock(), "reason": "données manquantes (pilote arrêté)"}
        if result is None:
            return
        done = R.settle(trade, result, spec, rc)
        self.store.record_range_trade({
            "trade_id": trade["id"], "symbol": symbol, "scenario": scenario, "variant": variant, "session_date": trade["session_date"],
            "rank": trade["rank"], "side": trade["side"], "signal_at": trade["signal_at"], "entered_at": trade["entered_at"],
            "exited_at": result["at"].isoformat(), "entry": trade["entry"], "stop": trade["stop"], "target": trade["target"],
            "exit_price": result["exit"], "lot": trade["lot"], "spread": trade["spread"], "net_rr": trade["net_rr"], **done,
            "reason": result["reason"], "hour": entered.hour,
            "detail": {"signal": trade["signal"], "mfe": trade.get("mfe"), "mae": trade.get("mae"), "risk": trade["risk"]}})
        st["sm"]["realised"] += done["money"]
        st["sm"]["pending"] = None
        st["cool_after"] = result["at"].isoformat()
        st["trade"] = None


def range_status(store, config: dict) -> dict:
    """What the page shows: per instrument and per version, the results so far, the open simulated trade and the last signals."""
    rc = R.range_config(config.get("range"))
    trades = store.range_trades()
    refused: dict[str, int] = {}
    for row in store.range_signals(since=None, limit=400):
        if row["status"] in ("refusé", "écarté", "annulé"):
            refused[row["reason"]] = refused.get(row["reason"], 0) + 1
    symbols = []
    for symbol in rc["symbols"]:
        spec = R.symbol_spec(rc, symbol)
        rows = [t for t in trades if t["symbol"] == symbol]
        versions = []
        for scenario, variant in streams_for(spec, rc):
            sub = [t for t in rows if t["scenario"] == scenario and t["variant"] == variant]
            state = json.loads(store.state_get(stream_key(symbol, scenario, variant)) or "null") or {}
            slots = []
            for name, hours in spec.get("slots", []):
                chosen = [t for t in sub if (t["hour"] in hours if hours else all(t["hour"] not in h for _, h in spec["slots"] if h))]
                slots.append({"name": name, **R.stats(chosen)})
            versions.append({"scenario": scenario, "variant": variant, **R.stats(sub),
                             "first_trade_only": R.stats([t for t in sub if t["rank"] == 1]),
                             "reentries": R.stats([t for t in sub if t["rank"] >= 2]), "slots": slots,
                             "open": state.get("trade"), "pending": (state.get("sm") or {}).get("pending"),
                             "range": (state.get("sm") or {}).get("fixed")})
        symbols.append({"symbol": symbol, "label": spec["label"], "scenarios": spec["scenarios"], "versions": versions})
    return {"simulate": rc["simulate"], "symbols": symbols, "refusals": sorted(refused.items(), key=lambda kv: -kv[1])[:8],
            "signals": store.range_signals(limit=12), "real_orders": 0,
            "last_pass": json.loads(store.state_get("range:last_pass") or "null")}

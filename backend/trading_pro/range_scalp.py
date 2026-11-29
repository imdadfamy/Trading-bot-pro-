"""Range scalping of the Asian session (gold, Wall Street 30): the rules only, shared by the live simulation and the offline replay.

Two scenarios, both on closed M5 bars:

* ``return``: price crosses a bound of the range, then a bar closes back inside it. Trade back to the middle of the range, stop
  beyond the extreme of the excursion.
* ``continuation``: a bar closes outside the (fixed) range, a later bar comes back to the bound and closes beyond it again.
  Target at a multiple of the stop distance, stop beyond the extreme of the retest.

Nothing here talks to a broker or to the store. A bar is ``Bar(open_t, close_t, o, h, l, c, spread)`` (bid prices, spread in price
units at the close); every price used to enter and to leave a trade is the executable one (ask to buy, bid to sell).
"""
from __future__ import annotations

import math
from collections import namedtuple
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from statistics import median

Bar = namedtuple("Bar", "open_t close_t o h l c spread")
STEP = timedelta(minutes=5)

SYMBOL_DEFAULTS = {
    "XAUUSD": {
        "label": "Or (XAUUSD)", "scenarios": ["return"], "kind": "rolling", "range_bars": 12, "range_hours": None,
        "signal_window": [0.0, 8.0], "max_trades": 3, "signal_valid_minutes": 10, "max_minutes": 15,
        "stop_margin_atr": 0.15, "min_net_rr": 0.5, "spread_ratio": 0.25, "max_spread": None, "width_atr": [1.5, 12.0],
        "accel_k": 3.0, "accel_bars": 3, "continuation_rr": 1.0, "min_stop": 0.2, "vpu": 100.0,
        "lot_min": 0.01, "lot_step": 0.01, "lot_max": 10.0,
        "slots": [["04h–05h UTC (heure la plus calme)", [4]], ["reste de la séance", None]]},
    "Wall Street 30": {
        "label": "US30 (Wall Street 30)", "scenarios": ["return", "continuation"], "kind": "fixed", "range_bars": 24,
        "range_hours": [0.0, 2.0], "signal_window": [2.0, 6.0], "max_trades": 2, "signal_valid_minutes": 10, "max_minutes": 15,
        "stop_margin_atr": 0.15, "min_net_rr": 0.5, "spread_ratio": 0.25, "max_spread": None, "width_atr": [1.5, 20.0],
        "accel_k": 3.0, "accel_bars": 3, "continuation_rr": 1.0, "min_stop": 3.0, "vpu": 1.0,
        "lot_min": 0.1, "lot_step": 0.1, "lot_max": 100.0,
        "slots": [["02h–04h UTC", [2, 3]], ["04h–06h UTC", [4, 5]]]},
}
DEFAULT_RANGE = {
    "simulate": True,                 # simulation only: this module never sends an order
    "symbols": ["XAUUSD", "Wall Street 30"],
    "risk_per_trade_pct": 0.25,       # risk budget of one trade, % of the equity
    "session_loss_pct": 0.75,         # no new entry once the session has lost this much, % of the equity
    "announcement_minutes": 30,       # no new entry this long before a high-impact US announcement
    "commission_per_lot": 0.0,        # round trip, account currency per lot (the broker's CFDs are spread-only: to confirm)
    "slippage": {"XAUUSD": 0.0, "Wall Street 30": 0.0},   # added against the trade at entry and at exit, in price units
    "twins": True,                    # every scenario also runs with the acceleration filter off, on the same bars
    "per_symbol": {},
}


def symbol_spec(config: dict, symbol: str) -> dict:
    base = deepcopy(SYMBOL_DEFAULTS.get(symbol) or SYMBOL_DEFAULTS["XAUUSD"])
    base.update((config.get("per_symbol") or {}).get(symbol) or {})
    return base


def range_config(saved: dict | None) -> dict:
    saved = saved or {}
    return {**deepcopy(DEFAULT_RANGE), **saved, "slippage": {**DEFAULT_RANGE["slippage"], **(saved.get("slippage") or {})},
            "per_symbol": dict(saved.get("per_symbol") or {})}


def range_error(raw: dict) -> str | None:
    """A refusal message naming the field, or None. Only what the operator can change is checked."""
    if not isinstance(raw, dict):
        return "range: objet attendu"
    for key, low, high in (("risk_per_trade_pct", 0.01, 5), ("session_loss_pct", 0.05, 20), ("announcement_minutes", 0, 240),
                           ("commission_per_lot", 0, 1000)):
        if key in raw:
            try:
                value = float(raw[key])
            except (TypeError, ValueError):
                return f"range.{key}: un nombre est attendu"
            if not low <= value <= high:
                return f"range.{key}: entre {low} et {high}"
    if "symbols" in raw and not (isinstance(raw["symbols"], list) and all(isinstance(s, str) and s for s in raw["symbols"])):
        return "range.symbols: une liste de symboles est attendue"
    for symbol, row in (raw.get("per_symbol") or {}).items():
        if not isinstance(row, dict):
            return f"range.per_symbol.{symbol}: objet attendu"
        for key, low, high in (("max_trades", 1, 10), ("signal_valid_minutes", 5, 60), ("max_minutes", 5, 240), ("stop_margin_atr", 0, 2),
                               ("min_net_rr", 0, 10), ("spread_ratio", 0, 5), ("accel_k", 1, 20), ("accel_bars", 1, 12),
                               ("continuation_rr", 0.2, 10)):
            if key in row:
                try:
                    value = float(row[key])
                except (TypeError, ValueError):
                    return f"range.per_symbol.{symbol}.{key}: un nombre est attendu"
                if not low <= value <= high:
                    return f"range.per_symbol.{symbol}.{key}: entre {low} et {high}"
        if "scenarios" in row and not (isinstance(row["scenarios"], list) and row["scenarios"]
                                       and all(s in ("return", "continuation") for s in row["scenarios"])):
            return f"range.per_symbol.{symbol}.scenarios: return et/ou continuation"
    return None


# ----------------------------------------------------------------------------------------------------------------- bars
def true_range(bars, i) -> float:
    b = bars[i]
    previous = bars[i - 1].c if i > 0 else b.o
    return max(b.h - b.l, abs(b.h - previous), abs(b.l - previous))


def atr(bars, i, n: int = 14) -> float | None:
    if i < n:
        return None
    return sum(true_range(bars, j) for j in range(i - n + 1, i + 1)) / n


def contiguous(bars, first: int, last: int) -> bool:
    return first >= 0 and all(bars[j].close_t - bars[j - 1].close_t == STEP for j in range(first + 1, last + 1))


def slot_medians(bars) -> dict[int, float]:
    """Median high-low of an M5 bar, by UTC hour: what "an abnormally large bar for this hour" is measured against."""
    by_hour: dict[int, list[float]] = {}
    for b in bars:
        by_hour.setdefault(b.open_t.hour, []).append(b.h - b.l)
    return {hour: median(values) for hour, values in by_hour.items() if len(values) >= 30}


def minutes_of_day(moment: datetime) -> float:
    return moment.hour * 60 + moment.minute + moment.second / 60


def in_window(moment: datetime, window) -> bool:
    return window[0] * 60 <= minutes_of_day(moment) < window[1] * 60


# ----------------------------------------------------------------------------------------------------------------- the state machine
def new_state() -> dict:
    return {"day": None, "pending": None, "fixed": None, "taken": 0, "resume_at": None, "realised": 0.0, "noted": None}


def _reset_day(state, moment) -> None:
    state.update(day=moment.date().isoformat(), pending=None, fixed=None, taken=0, resume_at=None, realised=0.0, noted=None)


def _fixed_range(state, spec, bars, i):
    """The range built from the first hours of the session, fixed when it ends. None until it is complete."""
    if state["fixed"] is not None:
        return state["fixed"]
    start, end = spec["range_hours"]
    moment = bars[i].close_t
    if minutes_of_day(moment) <= end * 60:  # the range is still being drawn
        return None
    day = moment.date()
    inside = [j for j in range(i + 1) if bars[j].open_t.date() == day and start * 60 <= minutes_of_day(bars[j].open_t) < end * 60]
    if len(inside) != spec["range_bars"] or not contiguous(bars, inside[0], inside[-1]):
        state["fixed"] = {"bad": "données manquantes dans le créneau du range"}
        return state["fixed"]
    hi, lo = max(bars[j].h for j in inside), min(bars[j].l for j in inside)
    value = atr(bars, inside[-1])
    if not value or not spec["width_atr"][0] <= (hi - lo) / value <= spec["width_atr"][1]:
        state["fixed"] = {"bad": "largeur du range hors des seuils", "width": round(hi - lo, 4)}
        return state["fixed"]
    state["fixed"] = {"hi": hi, "lo": lo, "mid": (hi + lo) / 2}
    return state["fixed"]


def _rolling_range(spec, bars, i):
    n = spec["range_bars"]
    first = i - n
    if first < 1 or not contiguous(bars, first - 1, i):
        return None
    hi, lo = max(bars[j].h for j in range(first, i)), min(bars[j].l for j in range(first, i))
    value = atr(bars, i - 1)
    if not value or not spec["width_atr"][0] <= (hi - lo) / value <= spec["width_atr"][1]:
        return {"bad": "largeur du range hors des seuils"}
    return {"hi": hi, "lo": lo, "mid": (hi + lo) / 2}


def _accelerated(spec, bars, i, medians) -> bool:
    for j in range(max(0, i - int(spec["accel_bars"]) + 1), i + 1):
        typical = medians.get(bars[j].open_t.hour)
        if typical and (bars[j].h - bars[j].l) > spec["accel_k"] * typical:
            return True
    return False


def feed(state: dict, spec: dict, scenario: str, bars, i: int, medians: dict, filter_on: bool):
    """Look at the closed bar ``bars[i]``. Returns ``(signal or None, events)``; ``state`` is updated in place.

    Events are the things worth journaling that are not a signal: a setup cancelled, a session discarded."""
    bar = bars[i]
    events: list[dict] = []
    if state["day"] != bar.close_t.date().isoformat():
        _reset_day(state, bar.close_t)
    if not in_window(bar.close_t, spec["signal_window"]) or state["taken"] >= spec["max_trades"]:
        state["pending"] = None
        return None, events
    if state["resume_at"] and bar.close_t < datetime.fromisoformat(state["resume_at"]):
        return None, events  # after an abnormal bar a new range is awaited
    valid = timedelta(minutes=spec["signal_valid_minutes"])
    if scenario == "return":
        rng = _fixed_range(state, spec, bars, i) if spec["kind"] == "fixed" else None
        pending = state["pending"]
        if pending is None:
            if spec["kind"] == "rolling":
                rng = _rolling_range(spec, bars, i)
            if rng is None:
                return None, events
            if "bad" in rng:
                if state.get("noted") != rng["bad"]:  # said once a day, not at every bar
                    state["noted"] = rng["bad"]
                    events.append({"kind": "discarded", "reason": rng["bad"]})
                return None, events
            up, down = bar.h > rng["hi"], bar.l < rng["lo"]
            if up and down:
                events.append({"kind": "cancelled", "reason": "les deux bornes sont franchies"})
                return None, events
            if not (up or down):
                return None, events
            pending = {"side": "SELL" if up else "BUY", "hi": rng["hi"], "lo": rng["lo"], "mid": rng["mid"],
                       "break_close": bar.close_t.isoformat(), "extreme": bar.h if up else bar.l}
            state["pending"] = pending
        else:
            hi, lo = pending["hi"], pending["lo"]
            if bar.close_t - datetime.fromisoformat(pending["break_close"]) > valid:
                state["pending"] = None
                events.append({"kind": "cancelled", "reason": "délai de validité dépassé"})
                return None, events
            up, down = bar.h > hi, bar.l < lo
            if (up and down) or (pending["side"] == "SELL" and down) or (pending["side"] == "BUY" and up):
                state["pending"] = None
                events.append({"kind": "cancelled", "reason": "la borne opposée est franchie avant la confirmation"})
                return None, events
            if pending["side"] == "SELL" and up:
                pending["extreme"] = max(pending["extreme"], bar.h)
            if pending["side"] == "BUY" and down:
                pending["extreme"] = min(pending["extreme"], bar.l)
        if not (pending["lo"] <= bar.c <= pending["hi"]):
            return None, events  # still outside: wait for a close back inside (until the validity ends)
        signal = {"scenario": "return", "side": pending["side"], "hi": pending["hi"], "lo": pending["lo"], "mid": pending["mid"],
                  "extreme": pending["extreme"], "level": pending["lo"] if pending["side"] == "BUY" else pending["hi"],
                  "bar_close": bar.close_t.isoformat(), "break_close": pending["break_close"]}
    else:  # continuation: the range is the fixed one
        rng = _fixed_range(state, spec, bars, i)
        if rng is None:
            return None, events
        if "bad" in rng:
            if state.get("noted") != rng["bad"]:
                state["noted"] = rng["bad"]
                events.append({"kind": "discarded", "reason": rng["bad"]})
            return None, events
        pending = state["pending"]
        if pending is None:
            if bar.c > rng["hi"]:
                state["pending"] = {"side": "BUY", "level": rng["hi"], "hi": rng["hi"], "lo": rng["lo"], "mid": rng["mid"],
                                    "break_close": bar.close_t.isoformat(), "extreme": None}
            elif bar.c < rng["lo"]:
                state["pending"] = {"side": "SELL", "level": rng["lo"], "hi": rng["hi"], "lo": rng["lo"], "mid": rng["mid"],
                                    "break_close": bar.close_t.isoformat(), "extreme": None}
            return None, events
        if bar.close_t - datetime.fromisoformat(pending["break_close"]) > valid:
            state["pending"] = None
            events.append({"kind": "cancelled", "reason": "délai de validité dépassé"})
            return None, events
        buy = pending["side"] == "BUY"
        if (buy and bar.l < rng["lo"]) or (not buy and bar.h > rng["hi"]):
            state["pending"] = None
            events.append({"kind": "cancelled", "reason": "la borne opposée est franchie avant la confirmation"})
            return None, events
        touched = bar.l <= pending["level"] if buy else bar.h >= pending["level"]
        if not touched:
            return None, events  # not back at the bound yet
        extreme = min(pending["extreme"] if pending["extreme"] is not None else bar.l, bar.l) if buy else \
            max(pending["extreme"] if pending["extreme"] is not None else bar.h, bar.h)
        beyond = bar.c > pending["level"] if buy else bar.c < pending["level"]
        if not beyond:
            state["pending"] = None  # it came back and closed inside: the breakout failed
            events.append({"kind": "cancelled", "reason": "le retest a clôturé dans le range"})
            return None, events
        signal = {"scenario": "continuation", "side": pending["side"], "hi": pending["hi"], "lo": pending["lo"], "mid": pending["mid"],
                  "extreme": extreme, "level": pending["level"], "bar_close": bar.close_t.isoformat(),
                  "break_close": pending["break_close"]}
    state["pending"] = None
    if filter_on and _accelerated(spec, bars, i, medians):
        state["resume_at"] = (bar.close_t + timedelta(minutes=spec["range_bars"] * 5 if spec["kind"] == "rolling" else 0)).isoformat()
        events.append({"kind": "refused", "reason": "accélération anormale", "signal": signal})
        return None, events
    return signal, events


# ----------------------------------------------------------------------------------------------------------------- entry, size, exit
def plan_entry(signal: dict, spec: dict, config: dict, *, bid: float, ask: float, atr_value: float, equity: float,
               realised: float, symbol: str) -> dict:
    """Check the setup against the executable quote and size it. ``{"ok": False, "reason": ...}`` or the trade to open."""
    side = signal["side"]
    buy = side == "BUY"
    spread = ask - bid
    slip = float((config.get("slippage") or {}).get(symbol, 0.0))
    entry = (ask + slip) if buy else (bid - slip)
    margin = max(spec["stop_margin_atr"] * atr_value, spread)
    if realised <= -config["session_loss_pct"] / 100.0 * equity:
        return {"ok": False, "reason": "limite de perte de séance atteinte"}
    if signal["scenario"] == "return":
        stop = signal["extreme"] - margin if buy else signal["extreme"] + margin
        target = signal["mid"]
        if (buy and entry >= target) or (not buy and entry <= target):
            return {"ok": False, "reason": "le milieu du range est déjà atteint"}
    else:
        stop = signal["extreme"] - margin if buy else signal["extreme"] + margin
        risk0 = abs(entry - stop)
        target = entry + spec["continuation_rr"] * risk0 if buy else entry - spec["continuation_rr"] * risk0
    risk, reward = abs(entry - stop), abs(target - entry)
    if (buy and stop >= entry) or (not buy and stop <= entry) or risk < spec["min_stop"]:
        return {"ok": False, "reason": "stop trop proche ou mal placé"}
    cost = (config["commission_per_lot"] / spec["vpu"]) + slip  # round trip, in price units
    if spec.get("max_spread") is not None and spread > spec["max_spread"]:
        return {"ok": False, "reason": "spread au-dessus du seuil"}
    if reward <= 0 or spread > spec["spread_ratio"] * reward:
        return {"ok": False, "reason": "spread trop grand par rapport au gain visé"}
    net_rr = (reward - cost) / (risk + cost)
    if net_rr < spec["min_net_rr"]:
        return {"ok": False, "reason": "gain net trop faible par rapport à la perte au stop", "net_rr": round(net_rr, 3)}
    budget = config["risk_per_trade_pct"] / 100.0 * equity
    raw = budget / ((risk + cost) * spec["vpu"])
    lot = math.floor(raw / spec["lot_step"] + 1e-9) * spec["lot_step"]
    lot = min(round(lot, 8), spec["lot_max"])
    if lot < spec["lot_min"]:
        return {"ok": False, "reason": "le lot minimum dépasse le budget de risque"}
    return {"ok": True, "side": side, "entry": entry, "stop": stop, "target": target, "lot": lot, "risk": risk, "reward": reward,
            "spread": spread, "net_rr": round(net_rr, 3), "budget": round(budget, 2)}


def walk(trade: dict, points, *, deadline: datetime, hard_end: datetime, slip: float = 0.0):
    """Follow an open trade through ``points`` (``(t, bid_lo, bid_hi, ask_lo, ask_hi, bid_c, ask_c)``, in time order).

    A long trade leaves at the bid, a short one at the ask. When stop and objective are both inside one point the stop is taken
    (the pessimistic order). Returns ``{"exit", "at", "reason"}`` or None while the trade is still open; ``trade`` keeps its
    best and worst excursion."""
    buy = trade["side"] == "BUY"
    for t, bid_lo, bid_hi, ask_lo, ask_hi, bid_c, ask_c in points:
        if t <= trade["entered_at"]:
            continue
        if t <= trade.get("walked_to", trade["entered_at"]):
            continue
        trade["walked_to"] = t
        if buy:
            trade["mfe"] = max(trade.get("mfe", 0.0), bid_hi - trade["entry"])
            trade["mae"] = max(trade.get("mae", 0.0), trade["entry"] - bid_lo)
            if bid_lo <= trade["stop"]:
                return {"exit": min(trade["stop"], bid_hi) - slip, "at": t, "reason": "stop"}
            if bid_hi >= trade["target"]:
                return {"exit": max(trade["target"], bid_lo) - slip, "at": t, "reason": "objectif"}
        else:
            trade["mfe"] = max(trade.get("mfe", 0.0), trade["entry"] - ask_lo)
            trade["mae"] = max(trade.get("mae", 0.0), ask_hi - trade["entry"])
            if ask_hi >= trade["stop"]:
                return {"exit": max(trade["stop"], ask_lo) + slip, "at": t, "reason": "stop"}
            if ask_lo <= trade["target"]:
                return {"exit": min(trade["target"], ask_hi) + slip, "at": t, "reason": "objectif"}
        if t >= hard_end:
            return {"exit": (bid_c - slip) if buy else (ask_c + slip), "at": t, "reason": "fin de session"}
        if t >= deadline:
            return {"exit": (bid_c - slip) if buy else (ask_c + slip), "at": t, "reason": "durée maximale"}
    return None


def settle(trade: dict, result: dict, spec: dict, config: dict) -> dict:
    """Money and R of a finished trade."""
    sign = 1.0 if trade["side"] == "BUY" else -1.0
    move = (result["exit"] - trade["entry"]) * sign
    money = move * trade["lot"] * spec["vpu"] - config["commission_per_lot"] * trade["lot"]
    return {"points": round(move, 6), "money": round(money, 4), "r": round(move / trade["risk"], 4) if trade["risk"] else 0.0}


def session_end(moment: datetime, spec: dict) -> datetime:
    """The UTC moment the signal window of the session containing ``moment`` ends: open trades are closed at it."""
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    hours = spec["signal_window"][1]
    end = day + timedelta(hours=hours)
    return end if end > moment else end + timedelta(days=1)


def stats(rows: list[dict]) -> dict:
    """Trades, mean net, mean win and loss, win rate and maximum drawdown of the cumulated money, for rows with ``money``."""
    if not rows:
        return {"trades": 0, "net": 0.0, "mean": 0.0, "win_rate": None, "mean_win": None, "mean_loss": None, "max_drawdown": 0.0}
    money = [r["money"] for r in rows]
    wins, losses = [m for m in money if m > 0], [m for m in money if m <= 0]
    peak = cum = worst = 0.0
    for m in money:
        cum += m
        peak = max(peak, cum)
        worst = max(worst, peak - cum)
    return {"trades": len(money), "net": round(sum(money), 2), "mean": round(sum(money) / len(money), 3),
            "win_rate": round(len(wins) / len(money), 3), "mean_win": round(sum(wins) / len(wins), 3) if wins else None,
            "mean_loss": round(sum(losses) / len(losses), 3) if losses else None, "max_drawdown": round(worst, 2)}

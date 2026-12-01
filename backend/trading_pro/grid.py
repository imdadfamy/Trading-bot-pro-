"""The grid: a cycle of up to N positions in one direction, closed together, started again at once.

Pure rules only (no broker, no clock, no store), shared by the simulation and the real demo orders so that both
follow exactly the same cycle. A cycle: a direction is chosen (by the director), a first position is opened, one more is
added each time the price moves one ``step`` against the last entry (up to ``positions``), and everything is closed when
the total gain reaches a minimum (once enough positions are open), when the global stop is reached, or when the session
ends. A new cycle then starts right away, until the target of the day, the loss of the day or the end of the window.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

DEFAULT_GRID = {
    "enabled": False,            # REAL demo orders: off by default, switched on by the operator
    "simulate": True,            # simulated grids on the real bars, no order at all
    "single_orders": "keep",     # what the single orders do on an instrument while the real grid works it: "keep" (both) or "pause"
    "symbols": ["XAUUSD"],
    "positions": 5,
    "open_mode": "all",          # "all": the N positions open together at the start of a cycle; "progressive": one more each time the price moves a step
    "step_atr": 1.5,             # step between two entries = step_atr x ATR(14), fixed when the cycle starts
    "close_min_positions": 5,    # the cycle closes at gain only once this many positions are open (1 = as soon as it is in gain)
    "min_gain_pct": 0.001, "min_gain_usd": None,   # minimum total gain to close a cycle (the larger of the two when both are set)
    "day_target_pct": 0.005, "day_target_usd": None,  # target of the day: the grid stops for the day at the first reached
    "max_day_loss_pct": 0.05,    # loss of the day (share of the capital at the start of the day, floating included) that closes the cycle and stops the
                                 # grid for the day. It was 50 %: two global stops of 30 % reached it only after the account had lost half (29 Nov night, gold)
    "real_lot_from_capital": False,  # REAL cycles need a fixed lot (general or per instrument). True brings the capital table back for them: the lot then
                                     # grows with the capital, and the loss of a cycle with it. The simulations always use the table.
    "max_open_risk_pct": None,   # cap on the risk of ALL the grids together (share of the capital); None = automatic: every grid at its global stop,
                                 # with the extra margin the risk engine adds on the dangerous side of Boom and Crash, plus 1 %
    "stop_global_pct": 0.15,     # loss of one cycle (share of the capital) that closes everything; also the broker-side emergency stop
    "window_start": "01:00", "window_end": "09:00", "hard_close": "13:00",  # Paris time
    "days": [0, 1, 2, 3, 4],     # Paris weekdays (Monday = 0)
    "announcement_minutes": 30,  # no cycle, and everything closed, this long before a scheduled US announcement
    "lot_base": 0.02, "lot_base_capital": 1000.0, "lot_per_capital": 0.01, "lot_capital_step": 500.0,
    "lot_max": 0.20, "lot_multiplier": 1.0, "fixed_lot": None,
    "analysis_min_gap_minutes": 1, "max_analyses_per_hour": 40, "direction_max_age_minutes": 5,
    "sim_steps": [1.0, 2.0],     # extra simulated grids with these steps (x ATR) beside the main one
    "sim_coin": True,            # and a simulated grid whose direction is a coin flip (does the direction matter?)
    "sim_day_limits": False,     # False: no day target and no day loss stops a SIMULATED grid (it is a measurement: stopped, it would hide the rest of the day)
    "value_per_unit": {"XAUUSD": 100.0},  # money per price unit per lot, used by the simulation (the broker's own value is used live)
    # Per instrument (anything left out follows the settings above): fixed_lot, step_atr, positions, window_start, window_end, hard_close,
    # all_days (true = every day, for a market that never closes such as the synthetic indices).
    # Pre-filled for the synthetic indices (a lot is worth about 1 $ per price unit there, so the gold table means nothing; these markets
    # never close). The lots come from the offline replay of six positions opened together: Volatility 10, Boom 500 and Crash 500 were
    # positive in every draw up to 1 to 2 lots with no global stop, and the stops began at 2 to 4 lots; the three Drift Switch were negative
    # in every draw at every lot (a drifting price runs away from the grid), so they get the smallest lot and are not recommended.
    "per_symbol": {name: {"fixed_lot": lot, "window_start": "00:00", "window_end": "23:59", "hard_close": "23:59", "all_days": True}
                   for name, lot in (("Volatility 10 Index", 1.0), ("Boom 500 Index", 0.5), ("Crash 500 Index", 0.5),
                                     ("Drift Switch Index 10", 0.25), ("Drift Switch Index 20", 0.25), ("Drift Switch Index 30", 0.25))},
}
LEGACY_DAY_LOSS = 0.50  # the former default of max_day_loss_pct: a saved 50 % that was never edited moves to the new default, once
# The first pre-filled lots, replaced by the ones above: a saved row that is still exactly one of these was never edited by the operator.
LEGACY_LOTS = {"Boom 500 Index": 12.0, "Crash 500 Index": 25.0, "Volatility 10 Index": 25.0,
               "Drift Switch Index 10": 40.0, "Drift Switch Index 20": 40.0, "Drift Switch Index 30": 20.0}


def merged_per_symbol(saved: dict | None) -> dict:
    """The pre-filled rows, over which the operator's own saved rows win; an old pre-filled row that was never edited gives way to the new one."""
    out = {name: dict(row) for name, row in DEFAULT_GRID["per_symbol"].items()}
    for name, row in (saved or {}).items():
        untouched = name in LEGACY_LOTS and row == {"fixed_lot": LEGACY_LOTS[name], "window_start": "00:00", "window_end": "23:59",
                                                    "hard_close": "23:59", "all_days": True}
        if not untouched:
            out[name] = row
    return out
SYMBOL_KEYS = ("fixed_lot", "step_atr", "positions", "window_start", "window_end", "hard_close", "all_days")
NUMBER_LIMITS = {
    "positions": (2, 10), "step_atr": (0.3, 10), "close_min_positions": (1, 10), "min_gain_pct": (0, 0.05), "min_gain_usd": (0, 100000),
    "day_target_pct": (0.0001, 1), "day_target_usd": (1, 10_000_000), "max_day_loss_pct": (0.01, 1), "stop_global_pct": (0.01, 1), "max_open_risk_pct": (0.01, 10),
    "announcement_minutes": (0, 240), "lot_base": (0.01, 100000), "lot_base_capital": (1, 10_000_000), "lot_per_capital": (0, 100),
    "lot_capital_step": (1, 10_000_000), "lot_max": (0.01, 100000), "lot_multiplier": (0.1, 10), "fixed_lot": (0.01, 100000),
    "analysis_min_gap_minutes": (1, 60), "max_analyses_per_hour": (1, 600), "direction_max_age_minutes": (1, 60)}
NULLABLE = {"min_gain_pct", "min_gain_usd", "day_target_pct", "day_target_usd", "fixed_lot", "max_open_risk_pct"}


def open_risk_cap(grid: dict) -> float:
    """The risk the grids may carry together, as a share of the capital: the operator's value, or enough for every ticked instrument to
    sit at its global stop at the same time (the risk engine counts 50 % more on the dangerous side of a spike index, hence 1.5)."""
    if grid.get("max_open_risk_pct") is not None:
        return float(grid["max_open_risk_pct"])
    return grid["stop_global_pct"] * 1.5 * max(1, len(grid["symbols"])) + 0.01
TIME_KEYS = ("window_start", "window_end", "hard_close")


def _is_number(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


def grid_error(item) -> str | None:
    """Why this grid setting is refused, or None when it is valid."""
    if not isinstance(item, dict) or set(item) - set(DEFAULT_GRID):
        return "grid must be a dictionary of known settings"
    for key in ("enabled", "simulate", "sim_coin", "real_lot_from_capital", "sim_day_limits"):
        if key in item and not isinstance(item[key], bool):
            return f"grid.{key} must be true or false"
    if item.get("open_mode", "all") not in ("all", "progressive"):
        return "grid.open_mode must be all or progressive"
    if item.get("single_orders", "keep") not in ("keep", "pause"):
        return "grid.single_orders must be keep or pause"
    symbols = item.get("symbols", [])
    if not isinstance(symbols, list) or len(symbols) > 12 or any(not isinstance(s, str) or not 1 <= len(s) <= 60 for s in symbols):
        return "grid.symbols must be a list of at most 12 instrument names"
    for key, (low, high) in NUMBER_LIMITS.items():
        if key in item and item[key] is None and key in NULLABLE:
            continue
        if key in item and not (_is_number(item[key]) and low <= item[key] <= high):
            return f"grid.{key} must be between {low} and {high}" + (" (or empty)" if key in NULLABLE else "")
    if "positions" in item and "close_min_positions" in item and item["close_min_positions"] > item["positions"]:
        return "grid.close_min_positions cannot exceed grid.positions"
    for key in TIME_KEYS:
        if key in item and not (isinstance(item[key], str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", item[key])):
            return f"grid.{key} must be a time such as 09:00"
    days = item.get("days", [])
    if not isinstance(days, list) or len(set(days)) != len(days) or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in days):
        return "grid.days must be a list of weekdays from 0 (Monday) to 6 (Sunday)"
    steps = item.get("sim_steps", [])
    if not isinstance(steps, list) or len(steps) > 3 or any(not _is_number(s) or not 0.3 <= s <= 10 for s in steps):
        return "grid.sim_steps must be at most 3 steps between 0.3 and 10 (x ATR)"
    own = item.get("per_symbol", {})
    if not isinstance(own, dict) or len(own) > 12:
        return "grid.per_symbol must map at most 12 instrument names to their own settings"
    for name, spec in own.items():
        if not isinstance(name, str) or not 1 <= len(name) <= 60 or not isinstance(spec, dict) or set(spec) - set(SYMBOL_KEYS):
            return "grid.per_symbol must map instrument names to " + ", ".join(SYMBOL_KEYS)
        for key in ("fixed_lot", "step_atr", "positions"):
            if spec.get(key) is not None and not (_is_number(spec[key]) and NUMBER_LIMITS[key][0] <= spec[key] <= NUMBER_LIMITS[key][1]):
                return f"grid.per_symbol.{key} must be between {NUMBER_LIMITS[key][0]} and {NUMBER_LIMITS[key][1]}"
        for key in TIME_KEYS:
            if spec.get(key) is not None and not (isinstance(spec[key], str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", spec[key])):
                return f"grid.per_symbol.{key} must be a time such as 09:00"
        if spec.get("all_days") is not None and not isinstance(spec["all_days"], bool):
            return "grid.per_symbol.all_days must be true or false"
    values = item.get("value_per_unit", {})
    if not isinstance(values, dict) or len(values) > 12 or any(not isinstance(k, str) or not _is_number(v) or not 0 < v <= 1_000_000 for k, v in values.items()):
        return "grid.value_per_unit must map instrument names to a positive value"
    return None


def real_lot_ready(grid: dict) -> bool:
    """Whether the REAL grid may open a cycle with these (already per-instrument) settings: it needs a fixed lot, unless the operator
    chose the capital table for real cycles."""
    return bool(grid.get("fixed_lot")) or bool(grid.get("real_lot_from_capital"))


def for_symbol(grid: dict, symbol: str) -> dict:
    """The grid settings that apply to ONE instrument: the general ones, adjusted by what was chosen for it."""
    spec = (grid.get("per_symbol") or {}).get(symbol) or {}
    out = {key: value for key, value in grid.items() if key != "per_symbol"}
    for key in ("fixed_lot", "step_atr", "positions", "window_start", "window_end", "hard_close"):
        if spec.get(key) is not None:
            out[key] = spec[key]
    if spec.get("all_days"):
        out["days"] = list(range(7))
    out["close_min_positions"] = min(out["close_min_positions"], out["positions"])
    return out


# ---------------------------------------------------------------- time: Paris, winter and summer
def _last_sunday(year: int, month: int) -> datetime:
    day = datetime(year, month, 31, tzinfo=timezone.utc)
    return day - timedelta(days=(day.weekday() + 1) % 7)


def paris_offset_hours(utc: datetime) -> int:
    """UTC+1 in winter, UTC+2 from the last Sunday of March to the last Sunday of October (01:00 UTC both times)."""
    start = _last_sunday(utc.year, 3).replace(hour=1)
    end = _last_sunday(utc.year, 10).replace(hour=1)
    return 2 if start <= utc < end else 1


def paris(utc: datetime) -> datetime:
    return (utc + timedelta(hours=paris_offset_hours(utc))).replace(tzinfo=None)


def _minutes(text: str) -> int:
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def session(now: datetime, grid: dict) -> dict:
    """Where the Paris clock stands against the window: new cycles/positions allowed, holding allowed, and the Paris date."""
    local = paris(now)
    minute = local.hour * 60 + local.minute
    day_ok = local.weekday() in grid["days"]
    start, end, hard = _minutes(grid["window_start"]), _minutes(grid["window_end"]), _minutes(grid["hard_close"])
    return {"date": local.strftime("%Y-%m-%d"), "allow_new": day_ok and start <= minute < end,
            "hold_ok": day_ok and start <= minute < max(hard, end), "paris": local.strftime("%H:%M")}


# ---------------------------------------------------------------- money
def lot_for(equity: float, grid: dict) -> float:
    """Lot of EACH position from the capital: the base lot at the base capital, then one more increment per capital step."""
    if grid.get("fixed_lot"):
        return round(float(grid["fixed_lot"]), 2)
    steps = max(int((equity - grid["lot_base_capital"]) // grid["lot_capital_step"]), 0)
    lot = (grid["lot_base"] + grid["lot_per_capital"] * steps) * grid["lot_multiplier"]
    return max(round(min(lot, grid["lot_max"]) - 1e-9, 2), 0.01)


def min_gain_money(grid: dict, equity: float) -> float:
    values = [v for v in (grid.get("min_gain_usd"), (grid.get("min_gain_pct") or 0) * equity if grid.get("min_gain_pct") else None) if v]
    return max(values) if values else 0.0


def day_target_money(grid: dict, equity: float) -> float | None:
    values = [v for v in (grid.get("day_target_usd"), grid["day_target_pct"] * equity if grid.get("day_target_pct") else None) if v]
    return min(values) if values else None


def floating(side: str, entries: list[tuple[float, float]], bid: float, ask: float, per_unit: float) -> float:
    """Money gained now by the open positions: a BUY closes on the bid, a SELL on the ask. entries = [(price, lot), ...]."""
    if side == "BUY":
        return sum(lot * per_unit * (bid - price) for price, lot in entries)
    return sum(lot * per_unit * (price - ask) for price, lot in entries)


SAFE_SHARE = 0.5  # a broker-side stop or target never goes further than this share of the price (it could reach zero)


def safe_distance(price: float, distance: float) -> float:
    """The emergency stop distance, kept inside the price: with a small lot on a low-priced instrument the global stop would lie
    below zero, which a broker refuses. A closer stop only exits earlier (a smaller loss), never later."""
    return min(distance, SAFE_SHARE * price)


def far_reward(price: float, distance: float) -> float:
    """The multiple of the stop distance for the far target that is never meant to be reached, kept above zero for a SELL."""
    return max(min(20.0, 0.4 * price / distance), 0.1) if distance > 0 else 20.0


def target_price(side: str, entries: list[tuple[float, float]], per_unit: float, gain_money: float, tick: float = 0.0) -> float | None:
    """The single price at which closing every position gains exactly ``gain_money`` (the broker-side target of every member).

    A BUY closes on the bid and a SELL on the ask, like ``floating``. The price is rounded to the tick AWAY from the entries, so the
    gain at the target is never below the wanted one. With no minimum gain the target is one tick beyond the average entry (the
    cycle only closes in gain). None when there is nothing to compute."""
    lots = sum(lot for _, lot in entries)
    if not entries or lots <= 0 or per_unit <= 0:
        return None
    weighted = sum(lot * price for price, lot in entries) / lots
    shift = max(gain_money, 0.0) / (per_unit * lots)
    if shift <= 0 and tick > 0:
        shift = tick
    price = weighted + shift if side == "BUY" else weighted - shift
    if tick > 0:
        steps = price / tick
        # a tiny tolerance keeps a price that is already on the grid from jumping one tick for a rounding error
        price = (math.ceil(steps - 1e-9) if side == "BUY" else math.floor(steps + 1e-9)) * tick
    return price


def emergency_stop(side: str, entries: list[tuple[float, float]], per_unit: float, loss_money: float) -> float:
    """The single price at which closing every position loses exactly ``loss_money`` (used as every member's broker-side stop)."""
    lots = sum(lot for _, lot in entries)
    weighted = sum(lot * price for price, lot in entries)
    shift = loss_money / per_unit
    return (weighted - shift) / lots if side == "BUY" else (weighted + shift) / lots


# ---------------------------------------------------------------- the cycle
def decide(cycle: dict, grid: dict, *, bid: float, ask: float, per_unit: float, equity: float, allow_new: bool, hold_ok: bool,
           halted: bool, low_bid=None, low_ask=None, high_bid=None, high_ask=None, max_adds: int | None = None) -> dict:
    """What the cycle does now. ``low_*``/``high_*`` are the extremes since the last look (a simulated bar); live they are the quote.

    Returns ``{"adds": [(price, lot), ...], "close": reason or None, "total": float}``. Additions are decided first, then the
    stop at the worst price, then the end of the session, then the gain; ``total`` is the money at the closing price."""
    side, step, lot = cycle["side"], cycle["step"], cycle["lot"]
    entries = [tuple(e) for e in cycle["entries"]]
    low_bid, low_ask = (bid if low_bid is None else low_bid), (ask if low_ask is None else low_ask)
    high_bid, high_ask = (bid if high_bid is None else high_bid), (ask if high_ask is None else high_ask)
    adds = []
    if allow_new and not halted:
        while len(entries) < grid["positions"] and (max_adds is None or len(adds) < max_adds):
            level = entries[-1][0] - step if side == "BUY" else entries[-1][0] + step
            touched = low_ask <= level if side == "BUY" else high_bid >= level
            if not touched:
                break
            entries.append((level, lot))
            adds.append((level, lot))
    stop_money = grid["stop_global_pct"] * cycle["equity0"]
    worst = floating(side, entries, low_bid, low_ask, per_unit) if side == "BUY" else floating(side, entries, high_bid, high_ask, per_unit)
    total = floating(side, entries, bid, ask, per_unit)
    if worst <= -stop_money:
        return {"adds": adds, "close": "stop global", "total": -stop_money}
    if not hold_ok or halted:
        return {"adds": adds, "close": "fin de session" if not hold_ok else "annonce américaine", "total": total}
    if len(entries) >= grid["close_min_positions"] and total >= min_gain_money(grid, cycle["equity0"]) and total > 0:
        return {"adds": adds, "close": "objectif du cycle", "total": total}
    return {"adds": adds, "close": None, "total": total}


def new_cycle(side: str, step: float, lot: float, equity0: float, price: float, now: datetime, **extra) -> dict:
    return {"side": side, "step": step, "lot": lot, "equity0": equity0, "entries": [(price, lot)], "started_at": now.isoformat(), **extra}


def day_state(previous: dict | None, date: str, equity: float) -> dict:
    """The record of the Paris day (a new one starts with the first look of a new date)."""
    if previous and previous.get("date") == date:
        return previous
    return {"date": date, "equity0": equity, "realised": 0.0, "cycles": 0, "done": None}


def day_finished(day: dict, grid: dict, floating_now: float = 0.0) -> str | None:
    """Why the grid is done for the day, or None."""
    if day.get("done"):
        return day["done"]
    target = day_target_money(grid, day["equity0"])
    if target is not None and day["realised"] >= target:
        return "objectif du jour"
    if day["realised"] + floating_now <= -grid["max_day_loss_pct"] * day["equity0"]:
        return "perte du jour"
    return None

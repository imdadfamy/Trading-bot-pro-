"""Exit management of a position: stop at the entry price (break-even) and trailing stop.

One set of pure functions serves two places, so that the simulation and the real orders follow the same rule:
the simulator walks real bars with it, and the pilot applies it to the open positions of the demo account.
A rule only ever TIGHTENS a stop: it never widens it, never removes it and never touches the target.
Distances are in R, the initial stop distance of the position (the "risk unit" used everywhere in the project).
"""
from __future__ import annotations

RULE_LIMITS = {"breakeven_at_r": (0.1, 10.0), "trail_start_r": (0.1, 10.0), "trail_distance_r": (0.1, 5.0)}
MIN_STEP_LIMITS = (0.0, 1.0)
DEFAULT_MIN_STEP_R = 0.1  # a stop is only moved by at least this much, to spare the broker and the journal


def _number(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


def rules_ok(spec, *, allow_enabled: bool = False, extra: tuple = ()) -> bool:
    """Is this dictionary a valid set of management settings (numbers inside their limits, nothing unknown)?"""
    if not isinstance(spec, dict):
        return False
    allowed = set(RULE_LIMITS) | {"min_step_r"} | set(extra) | ({"enabled"} if allow_enabled else set())
    if set(spec) - allowed:
        return False
    for key, (low, high) in {**RULE_LIMITS, "min_step_r": MIN_STEP_LIMITS}.items():
        if key in spec and spec[key] is not None and not (_number(spec[key]) and low <= spec[key] <= high):
            return False
    if "enabled" in spec and not isinstance(spec["enabled"], bool):
        return False
    return True


def clean_rules(raw) -> dict | None:
    """The active rules only, as floats; the trailing stop needs both its start and its distance. None = nothing active."""
    if not isinstance(raw, dict):
        return None
    out = {}
    if raw.get("breakeven_at_r") is not None:
        out["breakeven_at_r"] = float(raw["breakeven_at_r"])
    if raw.get("trail_start_r") is not None and raw.get("trail_distance_r") is not None:
        out["trail_start_r"] = float(raw["trail_start_r"])
        out["trail_distance_r"] = float(raw["trail_distance_r"])
    return out or None


def gain_r(side: str, entry: float, distance: float, price: float) -> float:
    """The open gain in R when the position could be closed at ``price`` (bid for a BUY, ask for a SELL)."""
    return ((price - entry) if side == "BUY" else (entry - price)) / distance


def tightened_stop(side: str, entry: float, distance: float, current_stop: float, peak_r: float, rules: dict | None) -> float | None:
    """The stop the rules ask for given the best gain reached so far, or None when it would not be tighter than the current one."""
    if not rules or distance <= 0:
        return None
    candidates = []
    breakeven = rules.get("breakeven_at_r")
    if breakeven is not None and peak_r >= breakeven:
        candidates.append(entry)
    start, trail = rules.get("trail_start_r"), rules.get("trail_distance_r")
    if start is not None and trail is not None and peak_r >= start:
        level = (peak_r - trail) * distance
        candidates.append(entry + level if side == "BUY" else entry - level)
    if not candidates:
        return None
    best = max(candidates) if side == "BUY" else min(candidates)
    tighter = best > current_stop if side == "BUY" else best < current_stop
    return best if tighter else None


def rules_for(config: dict, symbol: str) -> dict | None:
    """The rules applied to a REAL order on this instrument (None = fixed stop and target, as before)."""
    management = config.get("exit_management") or {}
    spec = (management.get("per_symbol") or {}).get(symbol) or {}
    enabled = spec["enabled"] if isinstance(spec.get("enabled"), bool) else bool(management.get("enabled"))
    if not enabled:
        return None
    merged = {key: (spec[key] if key in spec else management.get(key)) for key in RULE_LIMITS}
    rules = clean_rules(merged)
    if rules is None:
        return None
    step = spec["min_step_r"] if spec.get("min_step_r") is not None else management.get("min_step_r")
    rules["min_step_r"] = float(step) if _number(step) else DEFAULT_MIN_STEP_R
    return rules

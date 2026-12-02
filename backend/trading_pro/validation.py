"""Validation of the methods: does a method really pay, or did it only look good on the days we happened to see?

For every method (a decision arm followed on the real bars, the real single orders, a grid variant, a range scenario) the module reads the
journal and shows:

1. the results per day, per instrument and per version of the settings (the versions are rebuilt from the journal of the setting changes),
   with how much of the gain one single day makes;
2. the net result after the spread (already inside every stored result), a SLIPPAGE assumption (simulated methods only: a real fill already
   holds its own) and an ESTIMATE of the AI cost, then the worst trade, the worst day and the maximum drawdown;
3. a comparison on the SAME moments of the market with the coin (random decisions) and with a simple rule;
4. a verdict: "à explorer", "insuffisant" or "confirmé sur une nouvelle période".

The criteria are written down BEFORE the new period: ``freeze`` stores them (append-only, never edited) with the day the new period starts and
the list of the methods that were worth exploring at that moment. A method can only be confirmed on data that came AFTER that day, with exactly
those criteria, and only if it was on that list; changing the criteria after seeing results means freezing a new set with a new, later start.
Until something is frozen the criteria are provisional and no method can be confirmed.
"""
from __future__ import annotations

import bisect
import copy
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from math import sqrt
from statistics import mean, stdev

from .weekly_report import paired

COIN, SIMPLE = "random:coin", "rule:sma_cross"
REFERENCES = (COIN, SIMPLE)
FREEZE_PHRASE = "FIGER LES CRITÈRES DE VALIDATION"
MAX_DAYS_SHOWN = 60

DEFAULT_CRITERIA = {
    "min_trades": {"R": 100, "$": 30},   # fewer trades than this is "not enough evidence", not a verdict on the method
    "min_days": 5,                       # and spread over at least this many days
    "min_net_after_costs": 0.0,          # the net result after spread, slippage and AI cost must be above this
    "min_t_days": 2.0,                   # mean of the daily results over its standard error (days are the unit, trades of a day are not independent)
    "min_positive_days_share": 0.55,     # at least this share of the days must be positive
    "max_best_day_share": 0.40,          # no day may make more than this share of the total gain, and the gain without the best day stays positive
    "max_drawdown_over_net": 2.0,        # the maximum drawdown may not exceed this many times the net gain
    "vs_random": "better",               # compared with the coin on the same moments: the interval of the difference must be above zero
    "vs_simple": "not_worse",            # compared with the simple rule: the interval of the difference must not be below zero
    "slippage": {"r_per_trade": 0.02, "price_per_side": {"XAUUSD": 0.05, "Wall Street 30": 0.5, "default": 0.01}},
    "usd_per_r": 50.0,                   # what one R is worth in dollars (0.5 % risk of 10 000 $): turns the AI cost (dollars) into R for the methods in R
}
GRID_KEYS_SKIPPED = {"enabled", "simulate", "symbols", "single_orders", "sim_steps", "sim_coin", "analysis_min_gap_minutes", "max_analyses_per_hour",
                     "direction_max_age_minutes", "value_per_unit", "sim_day_limits"}
ARM_SECTION_KEYS = ("execution_arms", "timeframe", "symbol_timeframes", "horizon_bars", "stop_atr_multiple", "reward_multiple", "instrument_exit",
                    "model_variants", "skill_pack_size", "model_every_minutes")
MERGED_KEYS = ("grid", "exit_study", "exit_management", "range")


# ---------------------------------------------------------------- criteria
def criteria_error(criteria) -> str | None:
    """Why these criteria are refused, or None."""
    if not isinstance(criteria, dict) or set(criteria) - set(DEFAULT_CRITERIA):
        return "criteria must be a dictionary of known settings: " + ", ".join(DEFAULT_CRITERIA)

    def number(value, low, high):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high
    trades = criteria.get("min_trades", DEFAULT_CRITERIA["min_trades"])
    if not isinstance(trades, dict) or set(trades) != {"R", "$"} or not all(isinstance(v, int) and not isinstance(v, bool) and 5 <= v <= 100000 for v in trades.values()):
        return "min_trades must give a whole number from 5 to 100000 for R and for $"
    for key, low, high in (("min_days", 2, 365), ("min_net_after_costs", -1e9, 1e9), ("min_t_days", 0, 10), ("min_positive_days_share", 0, 1),
                           ("max_best_day_share", 0.05, 1), ("max_drawdown_over_net", 0, 100), ("usd_per_r", 0.1, 1e6)):
        if key in criteria and not number(criteria[key], low, high):
            return f"{key} must be a number between {low} and {high}"
    if criteria.get("vs_random", "better") not in ("better", "not_worse", "ignore") or criteria.get("vs_simple", "not_worse") not in ("better", "not_worse", "ignore"):
        return "vs_random and vs_simple must be better, not_worse or ignore"
    slippage = criteria.get("slippage", DEFAULT_CRITERIA["slippage"])
    if (not isinstance(slippage, dict) or set(slippage) - {"r_per_trade", "price_per_side"} or not number(slippage.get("r_per_trade", 0), 0, 5)
            or not isinstance(slippage.get("price_per_side", {}), dict)
            or any(not isinstance(k, str) or not number(v, 0, 1e6) for k, v in slippage.get("price_per_side", {}).items())):
        return "slippage must hold r_per_trade and price_per_side (a price per instrument and a default)"
    return None


def merged_criteria(overrides: dict | None = None) -> dict:
    out = copy.deepcopy(DEFAULT_CRITERIA)
    for key, value in (overrides or {}).items():
        out[key] = {**out[key], **value} if key in ("min_trades", "slippage") and isinstance(value, dict) else value
    problem = criteria_error(out)
    if problem:
        raise ValueError(problem)
    return out


def _parse(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- the versions of the settings, rebuilt from the journal
def _apply(config: dict, patch: dict) -> None:
    for key, value in patch.items():
        config[key] = {**(config.get(key) or {}), **value} if key in MERGED_KEYS and isinstance(value, dict) else copy.deepcopy(value)


def _section(config: dict, name: str):
    if name == "grid":
        return {k: v for k, v in (config.get("grid") or {}).items() if k not in GRID_KEYS_SKIPPED}
    if name == "range":
        return {k: v for k, v in (config.get("range") or {}).items() if k not in ("simulate", "symbols")}
    return {k: config.get(k) for k in ARM_SECTION_KEYS}


def version_timeline(store) -> dict:
    """{section: [(at, label, what changed)]}: a new version each time the settings that matter for that section changed."""
    from .autopilot import DEFAULT_CONFIG
    config = copy.deepcopy(DEFAULT_CONFIG)
    last: dict[str, str] = {}
    out: dict[str, list] = {"arms": [], "grid": [], "range": []}
    with store.journal.connect() as db:
        events = [(r["at"], r["kind"], json.loads(r["payload"])) for r in db.execute(
            "SELECT at, kind, payload FROM audit WHERE kind IN ('autopilot.config_changed','autopilot.config_migrated') ORDER BY seq")]
    for at, kind, payload in events:
        if "account" in payload:
            continue  # another account's own settings
        if kind == "autopilot.config_changed":
            _apply(config, payload.get("patch") or {})
        else:
            _apply(config, {"grid": {k: v["to"] for k, v in payload.items() if isinstance(v, dict) and "to" in v}})
        for name in out:
            digest = hashlib.sha256(json.dumps(_section(config, name), sort_keys=True, default=str).encode()).hexdigest()[:10]
            if last.get(name) != digest:
                if name in last:
                    old, new = (last_sections[name], _section(config, name))
                    changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
                else:
                    changed = []
                out[name].append((at, f"v{len(out[name]) + 1}", changed))
                last[name] = digest
        last_sections = {name: _section(config, name) for name in out}
    return out


def version_of(timeline: dict, section: str, when: str) -> str:
    steps = timeline.get(section) or []
    times = [step[0] for step in steps]
    i = bisect.bisect_right(times, when) - 1
    return steps[i][1] if i >= 0 else "v0"


# ---------------------------------------------------------------- the AI cost (an estimate: the journal keeps the cost per agent, not per method)
def ai_costs(store) -> dict:
    with store.journal.connect() as db:
        per_agent = {r["agent"]: r["avg"] for r in db.execute("SELECT agent, AVG(cost_usd) AS avg FROM model_usage GROUP BY agent")}
        analyses = db.execute("SELECT COUNT(*) FROM audit WHERE kind='autopilot.grid_analysis'").fetchone()[0]
    per_decision = (per_agent.get("graph") or 0.0) + (per_agent.get("quant") or 0.0)  # the forced consultation: graph and quant
    return {"per_agent": per_agent, "per_decision": per_decision, "analysis": per_decision, "analyses": analyses}


def _arm_ai_cost(arm: str, costs: dict) -> float:
    base = arm[5:] if arm.startswith("exit:") else arm
    if base.startswith(("rule:", "det:", "random:")):
        return 0.0
    agent = base.split(":", 1)[1] if ":" in base else ""
    per_agent = costs["per_agent"]
    if base == "ai:director":
        return costs["per_decision"] + (per_agent.get("director") or 0.0)
    if agent in ("graph", "quant", "news"):
        return per_agent.get(agent) or 0.0
    return costs["per_decision"]  # director variants: the consultation of graph and quant


# ---------------------------------------------------------------- the trades of every family, in one shape
def _trade(method, t, symbol, unit, gross, *, criteria, slip=0.0, ai_usd=0.0, cycle=None, section="arms"):
    ai = ai_usd / criteria["usd_per_r"] if unit == "R" else ai_usd  # the AI cost in the unit of the method
    return {"method": method, "t": t, "day": t[:10], "symbol": symbol, "unit": unit, "gross": float(gross), "slip": float(slip), "ai": float(ai),
            "ai_usd": float(ai_usd), "cycle": cycle, "section": section}


def _slip_price(criteria: dict, symbol: str) -> float:
    table = criteria["slippage"]["price_per_side"]
    return float(table.get(symbol, table.get("default", 0.0)))


def load_trades(store, criteria: dict, costs: dict) -> tuple[dict, dict]:
    """({method id: [trades]}, {method id: its label and family})."""
    trades: dict[str, list] = defaultdict(list)
    labels: dict[str, dict] = {}

    def add(method, label, family, unit, row):
        trades[method].append(row)
        labels.setdefault(method, {"label": label, "family": family, "unit": unit})

    with store.journal.connect() as db:
        for r in db.execute(
                "SELECT d.arm, d.symbol, d.at, d.cycle_id, o.r_multiple FROM decisions d JOIN decision_outcomes o ON o.decision_id=d.decision_id "
                "WHERE d.action IN ('BUY','SELL') AND d.arm NOT LIKE 'basket:%' AND o.r_multiple IS NOT NULL"):
            arm = r["arm"]
            family = "sorties (ombre)" if arm.startswith("exit:") else "ombre"
            add(arm, arm, family, "R", _trade(arm, r["at"], r["symbol"], "R", r["r_multiple"], criteria=criteria,
                                              slip=criteria["slippage"]["r_per_trade"], ai_usd=_arm_ai_cost(arm, costs), cycle=r["cycle_id"]))
        for r in db.execute("SELECT account_id, arm, symbol, opened_at, profit, decision_id FROM auto_orders "
                            "WHERE state='closed' AND COALESCE(basket_id,'')='' AND profit IS NOT NULL"):
            method = f"réel:{r['account_id']}:{r['arm']}"
            add(method, f"Ordres réels {r['arm']} ({'compte principal' if r['account_id'] == 'principal' else 'compte ' + r['account_id'][:8]})", "réel", "$",
                _trade(method, r["opened_at"], r["symbol"], "$", r["profit"], criteria=criteria, ai_usd=_arm_ai_cost(r["arm"], costs), cycle=r["decision_id"]))
        cycles = [dict(r) for r in db.execute("SELECT kind, variant, symbol, started_at, positions, lot, pnl, account_id FROM grid_cycles")]
        for r in db.execute("SELECT symbol, scenario, variant, entered_at, points, money, lot FROM range_trades"):
            method = f"range:{r['scenario']}:{r['variant']}"
            slip = 0.0
            if r["points"]:
                slip = abs(r["money"] / r["points"]) * _slip_price(criteria, r["symbol"]) * 2
            add(method, f"Range {r['scenario']} (filtre {'actif' if r['variant'] == 'on' else 'désactivé'})", "range (simulé)", "$",
                _trade(method, r["entered_at"], r["symbol"], "$", r["money"], criteria=criteria, slip=slip, section="range"))
        vpu = {}
        for row in db.execute("SELECT name, value FROM operational_state WHERE name LIKE 'grid:vpu:%'"):
            try:
                vpu[row["name"][9:]] = float(json.loads(row["value"]))
            except (TypeError, ValueError):
                pass
    director_cycles = sum(1 for c in cycles if c["variant"] != "coin")
    per_cycle_ai = (costs["analyses"] * costs["analysis"] / director_cycles) if director_cycles else 0.0
    for c in cycles:
        real = c["kind"] == "real"
        method = "grille:réelle" + ("" if c["account_id"] == "principal" else f":{c['account_id'][:8]}") if real else f"grille:simulée:{c['variant']}"
        label = "Grille réelle" if real else f"Grille simulée {c['variant']}" + (" (pile ou face)" if c["variant"] == "coin" else "")
        per_unit = vpu.get(c["symbol"], 100.0 if c["symbol"] == "XAUUSD" else 1.0)
        slip = 0.0 if real else (c["positions"] or 1) * (c["lot"] or 0.0) * per_unit * _slip_price(criteria, c["symbol"]) * 2
        add(method, label, "grille", "$", _trade(method, c["started_at"], c["symbol"], "$", c["pnl"], criteria=criteria, slip=slip,
                                                 ai_usd=0.0 if c["variant"] == "coin" else per_cycle_ai, section="grid"))
    return trades, labels


# ---------------------------------------------------------------- numbers
def _net(trade: dict) -> float:
    """After the slippage (simulated methods) and the AI cost; the spread is already inside the stored result."""
    return trade["gross"] - trade["slip"] - trade["ai"]


def metrics(rows: list[dict]) -> dict:
    """The numbers of a set of trades of one method (all in the method's own unit)."""
    rows = sorted(rows, key=lambda r: r["t"])
    if not rows:
        return {"n": 0, "days": 0}
    unit = rows[0]["unit"]
    nets = [_net(r) for r in rows]
    days: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for r, v in zip(rows, nets):
        days[r["day"]] += v
        counts[r["day"]] += 1
    values = list(days.values())
    total = sum(nets)
    best_day = max(days, key=days.get)
    worst_day = min(days, key=days.get)
    peak = drawdown = cumulative = 0.0
    for v in nets:
        cumulative += v
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
    t_days = None
    if len(values) >= 5 and stdev(values) > 0:
        t_days = mean(values) / (stdev(values) / sqrt(len(values)))
    cost_ai_usd = sum(r["ai_usd"] for r in rows)
    out = {"unit": unit, "n": len(rows), "days": len(days), "gross": round(sum(r["gross"] for r in rows), 4),
           "slippage": round(sum(r["slip"] for r in rows), 4), "ai_cost_usd": round(cost_ai_usd, 3),
           "net": round(total, 4), "mean_per_trade": round(total / len(rows), 5), "t_days": None if t_days is None else round(t_days, 2),
           "positive_days_share": round(sum(1 for v in values if v > 0) / len(values), 3),
           "best_day": {"day": best_day, "net": round(days[best_day], 4)}, "worst_day": {"day": worst_day, "net": round(days[worst_day], 4)},
           "best_day_share": round(days[best_day] / total, 3) if total > 0 else None,
           "net_without_best_day": round(total - days[best_day], 4), "worst_trade": round(min(nets), 4), "max_drawdown": round(drawdown, 4)}
    out["by_day"] = [{"day": d, "n": counts[d], "net": round(days[d], 4)} for d in sorted(days)][-MAX_DAYS_SHOWN:]
    for key in ("symbol", "version"):
        groups: dict[str, list] = defaultdict(list)
        for r, v in zip(rows, nets):
            groups[r.get(key, "?")].append((r["day"], v))
        out["by_" + ("instrument" if key == "symbol" else "version")] = [
            {key if key == "version" else "instrument": g, "n": len(vs), "days": len({d for d, _ in vs}), "net": round(sum(v for _, v in vs), 4),
             "mean": round(sum(v for _, v in vs) / len(vs), 5)} for g, vs in sorted(groups.items())]
    return out


def _by_cycle(rows):
    return {r["cycle"]: _net(r) for r in rows if r.get("cycle")}


def _by_symbol_day(rows):
    out: dict[tuple, float] = defaultdict(float)
    for r in rows:
        out[(r["symbol"], r["day"])] += _net(r)
    return dict(out)


def comparisons(method: str, rows: list[dict], trades: dict, labels: dict, count: int) -> dict:
    """The same moments of the market: the coin and the simple rule, pair by pair, for the methods where such a pair exists."""
    info = labels[method]
    none = lambda why: {"available": False, "why": why}
    if method in REFERENCES:
        return {"random": none("référence"), "simple": none("référence")}
    if info["family"] in ("ombre", "sorties (ombre)"):
        mine = _by_cycle(rows)
        return {"random": {"available": True, **paired(mine, _by_cycle(trades.get(COIN, [])), count)},
                "simple": {"available": True, **paired(mine, _by_cycle(trades.get(SIMPLE, [])), count)}}
    if info["family"] == "grille":
        mine = _by_symbol_day(rows)
        coin = _by_symbol_day(trades.get("grille:simulée:coin", []))
        if method == "grille:simulée:coin":
            return {"random": none("référence"), "simple": none("pas de règle simple stockée pour la grille")}
        return {"random": {"available": True, **paired(mine, coin, count)}, "simple": none("pas de règle simple stockée pour la grille")}
    if info["family"] == "range (simulé)" and method.endswith(":on"):
        twin = _by_symbol_day(trades.get(method[:-3] + ":off", []))
        return {"random": none("pas de version aléatoire du range"), "simple": {"available": True, **paired(_by_symbol_day(rows), twin, count)}}
    return {"random": none("pas de moments identiques stockés pour cette méthode"), "simple": none("pas de moments identiques stockés pour cette méthode")}


# ---------------------------------------------------------------- the criteria applied
def evaluate(m: dict, comparison: dict, criteria: dict) -> dict:
    """{"pass", "insufficient", "checks": [...]} for the numbers of a method and the criteria."""
    unit = m.get("unit", "R")
    need_n, need_days = criteria["min_trades"][unit], criteria["min_days"]
    checks = []

    def check(name, ok, value, limit, applicable=True):
        checks.append({"name": name, "ok": bool(ok), "value": value, "limit": limit, "applicable": applicable})
    n, days = m.get("n", 0), m.get("days", 0)
    check("assez de données", n >= need_n and days >= need_days, f"{n} trades, {days} jours", f"{need_n} trades, {need_days} jours")
    insufficient = not checks[0]["ok"]
    if n:
        check("gain net après coûts", m["net"] > criteria["min_net_after_costs"], m["net"], f"> {criteria['min_net_after_costs']}")
        check("régularité (t des jours)", m["t_days"] is not None and m["t_days"] >= criteria["min_t_days"], m["t_days"], f">= {criteria['min_t_days']}")
        check("jours positifs", m["positive_days_share"] >= criteria["min_positive_days_share"], m["positive_days_share"], f">= {criteria['min_positive_days_share']}")
        share = m["best_day_share"]
        check("pas un seul jour", m["net"] > 0 and (share is None or share <= criteria["max_best_day_share"]) and m["net_without_best_day"] > 0,
              {"part du meilleur jour": share, "gain sans lui": m["net_without_best_day"]}, f"part <= {criteria['max_best_day_share']}, gain sans lui > 0")
        check("baisse maximale", m["net"] > 0 and m["max_drawdown"] <= criteria["max_drawdown_over_net"] * m["net"], m["max_drawdown"],
              f"<= {criteria['max_drawdown_over_net']} x le gain")
    for key, name in (("random", "face au hasard"), ("simple", "face à la règle simple")):
        rule = criteria["vs_" + key]
        item = comparison.get(key) or {"available": False}
        usable = item.get("available") and item.get("difference") is not None and rule != "ignore"
        if not usable:
            check(name, True, None, rule, applicable=False)
            continue
        ok = item["clearly_better"] if rule == "better" else not item["clearly_worse"]
        check(name, ok, {"différence": item["difference"], "intervalle": item["interval"], "paires": item["n"]},
              "intervalle > 0" if rule == "better" else "intervalle pas sous 0")
    ok = not insufficient and all(c["ok"] for c in checks if c["applicable"])
    return {"pass": ok, "insufficient": insufficient, "checks": checks}


def _failed(evaluation: dict) -> list[str]:
    return [c["name"] for c in evaluation["checks"] if c["applicable"] and not c["ok"]]


# ---------------------------------------------------------------- the stored criteria (append-only)
def records(store) -> list[dict]:
    with store.journal.connect() as db:
        return [{"version": r["version"], "frozen_at": r["frozen_at"], "new_period_start": r["new_period_start"], "author": r["author"],
                 "criteria": json.loads(r["criteria"]), "candidates": json.loads(r["candidates"])}
                for r in db.execute("SELECT * FROM validation_criteria ORDER BY version")]


def freeze(store, *, overrides: dict | None = None, new_period_start: str | None = None, author: str, now: datetime | None = None,
           retain: str = "explorer") -> dict:
    """Write the criteria down BEFORE the new period: they cannot be edited afterwards, and only the methods retained right now can be confirmed
    (retain="explorer": those worth exploring at this instant; retain="all": every method that exists, so that nothing is chosen with hindsight).
    Changing them later means freezing a new set, with a new start that cannot be in the past."""
    if retain not in ("explorer", "all"):
        raise ValueError("retain must be explorer or all")
    now = now or datetime.now(timezone.utc)
    criteria = merged_criteria(overrides)
    start = _parse(new_period_start) if new_period_start else now
    if (now - start).total_seconds() > 120:
        raise ValueError("La nouvelle période doit commencer maintenant ou plus tard : on ne fige pas des critères après avoir vu les résultats.")
    provisional = build(store, now=now, record=None, criteria=criteria)
    keep = (lambda m: m["verdict"]["code"] != "reference") if retain == "all" else (lambda m: m["verdict"]["code"] == "explorer")
    candidates = sorted(m["id"] for m in provisional["methods"] if keep(m))
    previous = records(store)
    version = (previous[-1]["version"] + 1) if previous else 1
    with store.journal.connect() as db:
        db.execute("INSERT INTO validation_criteria(version, frozen_at, new_period_start, criteria, candidates, author) VALUES(?,?,?,?,?,?)",
                   (version, now.isoformat(), start.isoformat(), json.dumps(criteria, sort_keys=True), json.dumps(candidates), author))
    store.journal.log("validation.frozen", str(version), {"version": version, "new_period_start": start.isoformat(), "candidates": len(candidates), "retain": retain, "author": author})
    return records(store)[-1]


# ---------------------------------------------------------------- everything together
def _verdict(method: str, rows_before: list[dict], comparison_before: dict, rows_new: list[dict], comparison_new: dict,
             record: dict | None, criteria: dict) -> tuple[dict, dict]:
    """(verdict, the evaluation it rests on)."""
    if method in REFERENCES:
        return ({"code": "reference", "label": "Référence (non jugée)", "reasons": ["sert de comparaison aux autres méthodes"], "phase": "référence"},
                evaluate(metrics(rows_before), comparison_before, criteria))
    before = evaluate(metrics(rows_before), comparison_before, criteria)
    why_before = ["pas assez de données"] if before["insufficient"] else ["échoue : " + ", ".join(_failed(before))]
    if record is None:
        if before["pass"]:
            return ({"code": "explorer", "label": "À explorer", "phase": "critères provisoires",
                     "reasons": ["passe les critères provisoires ; rien n'est figé, aucune confirmation n'est possible tant que les critères ne sont pas figés"]}, before)
        return ({"code": "insuffisant", "label": "Insuffisant", "phase": "critères provisoires", "reasons": why_before}, before)
    if method not in record["candidates"]:
        if before["pass"]:
            return ({"code": "explorer", "label": "À explorer", "phase": "après le gel",
                     "reasons": ["passe les critères mais n'était pas retenue au moment du gel : elle ne peut pas être confirmée sur cette période"]}, before)
        return ({"code": "insuffisant", "label": "Insuffisant", "phase": "après le gel", "reasons": why_before}, before)
    after = evaluate(metrics(rows_new), comparison_new, criteria)
    m = metrics(rows_new)
    if after["insufficient"]:
        need = criteria["min_trades"][m.get("unit", rows_before[0]["unit"] if rows_before else "R")]
        return ({"code": "explorer", "label": "À explorer", "phase": "confirmation en attente",
                 "reasons": [f"retenue au gel ; nouvelle période : {m.get('n', 0)}/{need} trades, {m.get('days', 0)}/{criteria['min_days']} jours"]}, after)
    if after["pass"]:
        return ({"code": "confirme", "label": "Confirmé sur une nouvelle période", "phase": "nouvelle période",
                 "reasons": ["passe les critères figés sur les données postérieures au gel"]}, after)
    return ({"code": "insuffisant", "label": "Insuffisant", "phase": "nouvelle période",
             "reasons": ["échoue sur la nouvelle période : " + ", ".join(_failed(after))]}, after)


def build(store, *, now: datetime | None = None, record: dict | None = "active", criteria: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    history = records(store)
    if record == "active":
        record = history[-1] if history else None
    criteria = criteria or (record["criteria"] if record else merged_criteria())
    costs = ai_costs(store)
    trades, labels = load_trades(store, criteria, costs)
    timeline = version_timeline(store)
    for method, rows in trades.items():
        for r in rows:
            r["version"] = version_of(timeline, r["section"], r["t"])
    count = max(len(trades), 1)
    start = record["new_period_start"] if record else None
    split = lambda rows, new: [r for r in rows if (r["t"] >= start) == new] if start else (rows if not new else [])
    before = {k: split(v, False) for k, v in trades.items()}
    after = {k: split(v, True) for k, v in trades.items()}
    methods = []
    for method, rows in sorted(trades.items()):
        info = labels[method]
        comparison_all = comparisons(method, rows, trades, labels, count)
        comparison_before = comparisons(method, before[method], before, labels, count) if record else comparison_all
        comparison_new = comparisons(method, after[method], after, labels, count) if record else None
        verdict, evaluation = _verdict(method, before[method], comparison_before, after[method], comparison_new, record, criteria)
        item = {"id": method, **info, "all": metrics(rows), "comparison": comparison_all, "verdict": verdict, "checks": evaluation["checks"]}
        if record:
            item.update({"exploration": metrics(before[method]), "new_period": metrics(after[method]), "new_period_comparison": comparison_new,
                         "candidate": method in record["candidates"]})
        methods.append(item)
    order = {"confirme": 0, "explorer": 1, "insuffisant": 2, "reference": 3}
    methods.sort(key=lambda m: (order[m["verdict"]["code"]], -(m["all"].get("net") or 0) if m["all"].get("unit") == "$" else -(m["all"].get("mean_per_trade") or 0)))
    return {"generated_at": now.isoformat(), "unit_note": "R = multiple du stop (méthodes suivies sur les vraies bougies) ; $ = dollars (grilles, range, ordres réels)",
            "costs_note": "Spread déjà inclus dans chaque résultat stocké. Glissement : hypothèse des critères, méthodes simulées seulement (un ordre réel contient le sien). "
                          "Coût IA : estimation (le journal garde le coût par agent, pas par méthode), compté en dollars seulement sur les méthodes en dollars.",
            "criteria": {"frozen": record is not None, "version": record["version"] if record else None, "frozen_at": record["frozen_at"] if record else None,
                         "new_period_start": record["new_period_start"] if record else None, "candidates": record["candidates"] if record else [],
                         "values": criteria},
            "history": [{k: v for k, v in r.items() if k != "criteria"} | {"candidates": len(r["candidates"])} for r in history],
            "versions": {name: [{"at": at, "version": label, "changed": changed} for at, label, changed in steps] for name, steps in timeline.items()},
            "ai_cost": {"per_decision_usd": round(costs["per_decision"], 5), "per_agent": {k: round(v, 5) for k, v in costs["per_agent"].items()}},
            "methods": methods}

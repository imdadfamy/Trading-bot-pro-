import json
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trading_pro import validation as V
from trading_pro.store import ResearchStore

UTC = timezone.utc
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = ResearchStore(str(Path(self.folder.name) / "t.db"))
        self.n = 0
        self.pending = []

    # -- data
    def decide(self, arm, when, cycle, r, symbol="XAUUSD", action="BUY"):
        self.n += 1
        did = f"d{self.n}"
        self.pending.append(((did, cycle, symbol, when.isoformat(), "Asia", arm, action, "resolved", "{}"),
                             (did, (when + timedelta(minutes=30)).isoformat(), "target" if r > 0 else "stop", r, 5, 0.0, 0.0, 1.0, 1.0)))

    def flush(self):
        pending, self.pending = self.pending, []
        with self.store.journal.connect() as db:
            db.executemany("INSERT INTO decisions(decision_id, cycle_id, symbol, at, session, arm, action, status, detail) VALUES(?,?,?,?,?,?,?,?,?)", [p[0] for p in pending])
            db.executemany("INSERT INTO decision_outcomes(decision_id, resolved_at, result, r_multiple, bars_held, mfe_r, mae_r, entry, exit_price) "
                           "VALUES(?,?,?,?,?,?,?,?,?)", [p[1] for p in pending])

    def build(self, *args, **kw):
        self.flush()
        return V.build(self.store, *args, **kw)

    def freeze(self, *args, **kw):
        self.flush()
        return V.freeze(self.store, *args, **kw)

    def days(self, count, per_day, start=T0, prefix="c"):
        """(day index, trade index, moment, cycle id) for a series of days, with a few trades per day."""
        for d in range(count):
            for k in range(per_day):
                yield d, k, start + timedelta(days=d, minutes=10 * k), f"{prefix}{d}-{k}"

    def good_method(self, arm="forced:graph", count=10, per_day=20, edge=0.6, seed=1, start=T0, prefix="c"):
        """A method with a real edge over the coin on the same cycles, spread evenly over the days."""
        rng = random.Random(seed)
        for d, k, when, cycle in self.days(count, per_day, start, prefix):
            self.decide(arm, when, cycle, round(rng.choice([-1.0, 1.0, 1.0, -1.0]) + edge, 3))
            self.decide(V.COIN, when, cycle, round(rng.choice([-1.0, 1.0]), 3))
            self.decide(V.SIMPLE, when, cycle, round(rng.choice([-1.0, 1.0, -1.0]), 3))

    def method(self, report, method_id):
        return next(m for m in report["methods"] if m["id"] == method_id)


class MetricsTests(Base):
    def row(self, day, net, minute=0, unit="$", slip=0.0, ai=0.0):
        t = (T0 + timedelta(days=day, minutes=minute)).isoformat()
        return {"method": "m", "t": t, "day": t[:10], "symbol": "XAUUSD", "unit": unit, "gross": net, "slip": slip, "ai": ai, "ai_usd": ai,
                "cycle": None, "section": "grid", "version": "v1"}

    def test_the_numbers_of_a_method_show_what_a_single_day_makes_the_worst_loss_and_the_drawdown(self):
        rows = [self.row(0, 100), self.row(1, -30), self.row(2, -30, 1), self.row(2, -20, 2), self.row(3, 10), self.row(4, 5), self.row(5, 5)]
        m = V.metrics(rows)
        self.assertEqual((m["n"], m["days"], m["net"]), (7, 6, 40.0))
        self.assertEqual(m["best_day"], {"day": "2026-12-01", "net": 100.0})
        self.assertAlmostEqual(m["best_day_share"], 2.5)                           # one day makes 250 % of the total: the rest lost money
        self.assertEqual(m["net_without_best_day"], -60.0)
        self.assertEqual((m["worst_trade"], m["worst_day"]["net"]), (-30.0, -50.0))
        self.assertEqual(m["max_drawdown"], 80.0)                                   # from the peak of 100 down to 20
        self.assertEqual(m["positive_days_share"], round(4 / 6, 3))
        self.assertEqual({d["day"]: d["net"] for d in m["by_day"]}["2026-12-03"], -50.0)

    def test_the_slippage_and_the_ai_cost_are_taken_off_and_shown(self):
        rows = [self.row(d, 10, slip=1.0, ai=0.5) for d in range(6)]
        m = V.metrics(rows)
        self.assertEqual((m["gross"], m["slippage"], m["ai_cost_usd"], m["net"]), (60.0, 6.0, 3.0, 51.0))
        self.assertEqual(m["mean_per_trade"], 8.5)
        self.assertGreater(m["t_days"] or 0, 0) if m["t_days"] else None            # no spread of results between days: no t
        self.assertEqual(V.metrics([]), {"n": 0, "days": 0})

    def test_the_results_are_split_by_instrument_and_by_version_of_the_settings(self):
        a, b = self.row(0, 10), self.row(1, 20)
        b["symbol"], b["version"] = "Boom 500 Index", "v2"
        m = V.metrics([a, b])
        self.assertEqual({x["instrument"]: x["net"] for x in m["by_instrument"]}, {"XAUUSD": 10.0, "Boom 500 Index": 20.0})
        self.assertEqual({x["version"]: x["n"] for x in m["by_version"]}, {"v1": 1, "v2": 1})


class VersionTests(Base):
    def change(self, when, patch):
        with self.store.journal.connect() as db:
            db.execute("INSERT INTO audit(at, kind, correlation_id, payload) VALUES(?,?,?,?)",
                       (when.isoformat(), "autopilot.config_changed", "global", json.dumps({"patch": patch, "author": "t"})))

    def test_a_new_version_starts_only_when_a_setting_that_matters_for_the_section_changes(self):
        self.change(T0, {"grid": {"positions": 6, "fixed_lot": 0.5}})
        self.change(T0 + timedelta(days=1), {"grid": {"enabled": True, "symbols": ["XAUUSD"]}})         # a switch, not a parameter: same version
        self.change(T0 + timedelta(days=2), {"grid": {"positions": 4}})                                  # a parameter: new version
        self.change(T0 + timedelta(days=3), {"model_every_minutes": 45})                                # another section
        self.change(T0 + timedelta(days=4), {"grid": {"positions": 4}, "range": {"slippage": {"XAUUSD": 0.1}}})
        timeline = V.version_timeline(self.store)
        self.assertEqual([(v[1]) for v in timeline["grid"]], ["v1", "v2"])
        self.assertIn("positions", timeline["grid"][1][2])
        self.assertEqual([v[1] for v in timeline["arms"]], ["v1", "v2"])
        self.assertEqual(V.version_of(timeline, "grid", (T0 + timedelta(days=1)).isoformat()), "v1")
        self.assertEqual(V.version_of(timeline, "grid", (T0 + timedelta(days=2, hours=1)).isoformat()), "v2")
        self.assertEqual(V.version_of(timeline, "grid", (T0 - timedelta(days=1)).isoformat()), "v0")      # before any recorded change
        self.assertEqual(len(timeline["range"]), 2)

    def test_the_settings_of_another_account_are_not_a_version_of_the_main_one(self):
        with self.store.journal.connect() as db:
            db.execute("INSERT INTO audit(at, kind, correlation_id, payload) VALUES(?,?,?,?)",
                       (T0.isoformat(), "autopilot.config_changed", "global", json.dumps({"patch": {"grid": {"positions": 9}}, "account": "a1"})))
        self.assertEqual(V.version_timeline(self.store)["grid"], [])


class JudgementTests(Base):
    def test_a_method_with_a_real_edge_over_the_same_moments_is_worth_exploring_and_the_coin_and_the_simple_rule_are_only_references(self):
        self.good_method(count=10, per_day=20)
        report = self.build(now=T0 + timedelta(days=11))
        good = self.method(report, "forced:graph")
        self.assertEqual(good["all"]["n"], 200)
        self.assertEqual(good["verdict"]["code"], "explorer", good["verdict"])
        self.assertTrue(good["comparison"]["random"]["clearly_better"])                       # on the same cycles
        self.assertEqual(self.method(report, V.COIN)["verdict"]["code"], "reference")
        self.assertEqual(self.method(report, V.SIMPLE)["verdict"]["code"], "reference")
        self.assertIn("provisoires", good["verdict"]["phase"])
        self.assertFalse(report["criteria"]["frozen"])
        self.assertEqual({c["name"]: c["ok"] for c in good["checks"]}["pas un seul jour"], True)

    def test_a_method_that_does_not_beat_the_coin_or_depends_on_one_day_or_has_too_few_trades_is_insufficient(self):
        self.good_method(arm="forced:quant", edge=0.0, seed=7)                                 # no edge
        for d, k, when, cycle in self.days(10, 20):                                               # one great day, losses everywhere else
            self.decide("det:graph", when, cycle, 30.0 if (d == 3 and k == 0) else -0.2)
        for d, k, when, cycle in self.days(3, 5):
            self.decide("skills:graph", when, f"s{d}-{k}", 1.0)                                    # a perfect record, but 15 trades
        report = self.build(now=T0 + timedelta(days=11))
        self.assertEqual(self.method(report, "forced:quant")["verdict"]["code"], "insuffisant")
        one_day = self.method(report, "det:graph")
        self.assertEqual(one_day["verdict"]["code"], "insuffisant")
        self.assertIn("pas un seul jour", one_day["verdict"]["reasons"][0])
        few = self.method(report, "skills:graph")
        self.assertEqual((few["verdict"]["code"], few["verdict"]["reasons"]), ("insuffisant", ["pas assez de données"]))

    def test_the_slippage_assumption_can_turn_a_thin_edge_into_a_loss(self):
        self.good_method(edge=0.02)
        thin = self.method(self.build(now=T0 + timedelta(days=11)), "forced:graph")["all"]
        costly = self.method(self.build(now=T0 + timedelta(days=11), criteria=V.merged_criteria({"slippage": {"r_per_trade": 0.5}})),
                             "forced:graph")["all"]
        self.assertGreater(thin["net"], costly["net"] + 90)                                        # 200 trades x 0.48 R of extra cost
        self.assertEqual(costly["slippage"], 100.0)

    def test_the_criteria_are_validated(self):
        self.assertIsNone(V.criteria_error(V.DEFAULT_CRITERIA))
        for bad in ({"nope": 1}, {"min_days": 0}, {"vs_random": "maybe"}, {"min_trades": {"R": 1, "$": 30}}, {"slippage": {"r_per_trade": -1}}):
            with self.assertRaises(ValueError):
                V.merged_criteria(bad)
        self.assertEqual(V.merged_criteria({"min_days": 7})["min_days"], 7)
        self.assertEqual(V.merged_criteria({"min_trades": {"R": 50}})["min_trades"], {"R": 50, "$": 30})


class FreezeTests(Base):
    NOW = T0 + timedelta(days=11)

    def test_freezing_writes_the_criteria_the_start_of_the_new_period_and_the_methods_worth_exploring_and_nothing_can_be_edited(self):
        self.good_method(count=10, per_day=20)
        record = self.freeze(overrides={"min_days": 4}, author="t", now=self.NOW)
        self.assertEqual((record["version"], record["new_period_start"]), (1, self.NOW.isoformat()))
        self.assertEqual(record["criteria"]["min_days"], 4)
        self.assertEqual(record["candidates"], ["forced:graph"])                                   # the coin and the simple rule are references, not candidates
        report = self.build(now=self.NOW)
        self.assertTrue(report["criteria"]["frozen"])
        self.assertEqual(report["criteria"]["candidates"], ["forced:graph"])
        self.assertIn("validation.frozen", [e["kind"] for e in self.store.journal.events(10)])
        second = self.freeze(new_period_start=(self.NOW + timedelta(days=2)).isoformat(), author="t", now=self.NOW + timedelta(days=1))
        self.assertEqual(second["version"], 2)                                                     # a change is a NEW set, the first one stays as it was
        self.assertEqual(V.records(self.store)[0]["criteria"]["min_days"], 4)
        self.assertEqual(V.records(self.store)[0]["new_period_start"], self.NOW.isoformat())

    def test_the_new_period_cannot_start_in_the_past_and_the_criteria_must_be_valid(self):
        self.good_method()
        with self.assertRaises(ValueError) as ctx:
            self.freeze(new_period_start=(self.NOW - timedelta(days=3)).isoformat(), author="t", now=self.NOW)
        self.assertIn("après avoir vu", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.freeze(overrides={"min_days": 0}, author="t", now=self.NOW)
        self.assertEqual(V.records(self.store), [])

    def test_a_retained_method_waits_for_the_new_period_then_is_confirmed_only_on_data_after_the_freeze(self):
        self.good_method(count=10, per_day=20)
        self.freeze(overrides={"min_days": 4}, author="t", now=self.NOW)
        waiting = self.method(self.build(now=self.NOW + timedelta(hours=1)), "forced:graph")
        self.assertEqual(waiting["verdict"]["code"], "explorer")
        self.assertIn("0/100 trades", waiting["verdict"]["reasons"][0])                            # nothing happened after the freeze yet
        self.assertEqual(waiting["new_period"], {"n": 0, "days": 0})
        self.good_method(count=6, per_day=20, seed=2, start=self.NOW + timedelta(hours=1), prefix="n")  # the same edge keeps going in the new period
        report = self.build(now=self.NOW + timedelta(days=8))
        confirmed = self.method(report, "forced:graph")
        self.assertEqual(confirmed["verdict"]["code"], "confirme", confirmed["verdict"])
        self.assertEqual(confirmed["new_period"]["n"], 120)
        self.assertEqual(confirmed["exploration"]["n"], 200)                                        # what was seen before is kept apart

    def test_a_retained_method_that_fails_on_the_new_period_is_insufficient_and_a_method_not_retained_is_never_confirmed(self):
        self.good_method(count=10, per_day=20)
        for d, k, when, cycle in self.days(10, 20):
            self.decide("det:graph", when, cycle, -0.5)                                              # a loser: not retained
        self.freeze(overrides={"min_days": 4}, author="t", now=self.NOW)
        later = self.NOW + timedelta(hours=1)
        self.good_method(count=6, per_day=20, edge=-0.9, seed=3, start=later, prefix="n")            # the edge disappears on new data
        for d, k, when, cycle in self.days(6, 20, later, "n"):
            self.decide("det:graph", when, cycle, 1.0)                                               # the loser is great afterwards ...
        report = self.build(now=self.NOW + timedelta(days=8))
        self.assertEqual(self.method(report, "forced:graph")["verdict"]["code"], "insuffisant")
        self.assertIn("nouvelle période", self.method(report, "forced:graph")["verdict"]["reasons"][0])
        late = self.method(report, "det:graph")
        self.assertNotEqual(late["verdict"]["code"], "confirme")                                     # ... but it was not retained: it cannot be confirmed
        self.assertFalse(late["candidate"])


class FreezeAllTests(Base):
    def test_retaining_all_methods_keeps_every_method_but_the_references_and_a_loser_can_then_be_judged_on_the_new_period(self):
        self.good_method(count=10, per_day=20)
        for d, k, when, cycle in self.days(10, 20):
            self.decide("det:graph", when, cycle, -0.5)
        now = T0 + timedelta(days=11)
        self.assertEqual(self.freeze(author="t", now=now)["candidates"], ["forced:graph"])
        record = self.freeze(author="t", now=now + timedelta(seconds=1), retain="all")
        self.assertEqual(record["candidates"], ["det:graph", "forced:graph"])
        self.assertTrue(self.method(self.build(now=now + timedelta(days=1)), "det:graph")["candidate"])
        with self.assertRaises(ValueError):
            self.freeze(author="t", now=now, retain="some")


class FamiliesTests(Base):
    def test_grids_and_range_and_real_orders_are_read_in_dollars_with_their_own_comparisons(self):
        with self.store.journal.connect() as db:
            for d in range(8):
                for k in range(5):
                    when = (T0 + timedelta(days=d, minutes=k * 10)).isoformat()
                    for variant, pnl in (("x1", 3.0 + (k % 2)), ("coin", -1.0 + (k % 3))):
                        db.execute("INSERT INTO grid_cycles(cycle_id, kind, variant, symbol, started_at, ended_at, side, positions, step, lot, equity0, pnl, reason, detail, account_id) "
                                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"g{variant}{d}{k}", "sim", variant, "XAUUSD", when, when, "BUY", 6, 1.0, 0.1, 10000.0, pnl, "x", "{}", "principal"))
                    db.execute("INSERT INTO range_trades(trade_id, symbol, scenario, variant, session_date, rank, side, signal_at, entered_at, exited_at, entry, stop, target, exit_price, lot, "
                               "spread, net_rr, points, money, r, reason, hour, detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (f"r{d}{k}", "XAUUSD", "return", "on", when[:10], 1, "BUY", when, when, when, 1, 1, 1, 1, 0.1, 0.1, 1, 2.0, 5.0, 0.5, "objectif", 1, "{}"))
                    db.execute("INSERT INTO range_trades(trade_id, symbol, scenario, variant, session_date, rank, side, signal_at, entered_at, exited_at, entry, stop, target, exit_price, lot, "
                               "spread, net_rr, points, money, r, reason, hour, detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (f"o{d}{k}", "XAUUSD", "return", "off", when[:10], 1, "BUY", when, when, when, 1, 1, 1, 1, 0.1, 0.1, 1, 2.0, 4.0, 0.4, "objectif", 1, "{}"))
        report = self.build(now=T0 + timedelta(days=9))
        grid = self.method(report, "grille:simulée:x1")
        self.assertEqual((grid["unit"], grid["all"]["n"], grid["family"]), ("$", 40, "grille"))
        self.assertTrue(grid["comparison"]["random"]["available"])                                   # against the coin variant, same symbol and day
        self.assertFalse(grid["comparison"]["simple"]["available"])
        self.assertGreater(grid["all"]["slippage"], 0)                                               # a simulated grid pays the slippage assumption
        range_on = self.method(report, "range:return:on")
        self.assertTrue(range_on["comparison"]["simple"]["available"])                               # the version without the filter is the simple rule
        self.assertFalse(range_on["comparison"]["random"]["available"])
        self.assertAlmostEqual(range_on["all"]["slippage"], 40 * (5.0 / 2.0) * 0.05 * 2)             # money per point x price slippage x two sides

    def test_a_real_order_keeps_its_own_fills_and_an_empty_journal_gives_an_empty_report(self):
        self.assertEqual(self.build(now=T0)["methods"], [])
        self.store.record_order(decision_id="o1", symbol="XAUUSD", arm="forced:director", side="BUY", state="closed", opened_at=T0, volume=0.1,
                                position_ticket=1, entry=1.0, stop_loss=0.9, take_profit=1.2)
        self.store.close_order("o1", state="closed", profit=12.5, reason="objectif", now=T0 + timedelta(hours=1))
        m = self.method(self.build(now=T0 + timedelta(days=1)), "réel:principal:forced:director")
        self.assertEqual((m["all"]["gross"], m["all"]["slippage"], m["family"]), (12.5, 0.0, "réel"))


if __name__ == "__main__":
    unittest.main()

import json
import random
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace as NS
from uuid import uuid4

import test_autopilot as base
import test_autopilot_exec as ex
import test_report as rep
from trading_pro import autopilot, autopilot_stats, weekly_report
from trading_pro.autopilot import resolve_trade, trade_plan
from trading_pro.broker import MAGIC
from trading_pro.exit_rules import clean_rules, gain_r, rules_for, rules_ok, tightened_stop

C = base.candle
STEP, T = base.STEP, base.LAST_CLOSE


def bar(n, *, open_, high, low, close, spread=0.0):
    return C("S", T + STEP * n, close, high=high, low=low, open_=open_, spread=spread)


class RulePureTests(unittest.TestCase):
    TRAIL = {"trail_start_r": 1.0, "trail_distance_r": 1.0}

    def test_a_trailing_stop_follows_the_best_gain_and_never_loosens(self):
        # BUY at 100, stop 99 (R = 1): nothing before +1 R, then the stop sits one R behind the best gain
        self.assertIsNone(tightened_stop("BUY", 100.0, 1.0, 99.0, 0.9, self.TRAIL))
        self.assertAlmostEqual(tightened_stop("BUY", 100.0, 1.0, 99.0, 1.5, self.TRAIL), 100.5)
        self.assertIsNone(tightened_stop("BUY", 100.0, 1.0, 100.5, 1.5, self.TRAIL))  # already there
        self.assertIsNone(tightened_stop("BUY", 100.0, 1.0, 101.0, 1.5, self.TRAIL))  # never loosened
        self.assertAlmostEqual(tightened_stop("SELL", 100.0, 1.0, 101.0, 1.5, self.TRAIL), 99.5)
        self.assertIsNone(tightened_stop("SELL", 100.0, 1.0, 99.0, 1.5, self.TRAIL))

    def test_break_even_moves_the_stop_to_the_entry_once(self):
        rules = {"breakeven_at_r": 1.0}
        self.assertIsNone(tightened_stop("BUY", 100.0, 1.0, 99.0, 0.99, rules))
        self.assertEqual(tightened_stop("BUY", 100.0, 1.0, 99.0, 1.0, rules), 100.0)
        self.assertEqual(tightened_stop("SELL", 100.0, 1.0, 101.0, 2.0, rules), 100.0)
        # both rules: the tighter one wins
        both = {"breakeven_at_r": 0.5, **self.TRAIL}
        self.assertAlmostEqual(tightened_stop("BUY", 100.0, 1.0, 99.0, 2.0, both), 101.0)
        self.assertIsNone(tightened_stop("BUY", 100.0, 0.0, 99.0, 2.0, both))
        self.assertIsNone(tightened_stop("BUY", 100.0, 1.0, 99.0, 2.0, None))

    def test_the_open_gain_is_measured_on_the_exit_price_in_r(self):
        self.assertAlmostEqual(gain_r("BUY", 100.0, 2.0, 103.0), 1.5)
        self.assertAlmostEqual(gain_r("SELL", 100.0, 2.0, 103.0), -1.5)

    def test_the_rules_are_validated_and_cleaned(self):
        self.assertTrue(rules_ok({"breakeven_at_r": 1, "trail_start_r": 1.5, "trail_distance_r": 0.5, "min_step_r": 0.1}))
        for bad in ({"breakeven_at_r": 0.01}, {"trail_distance_r": 9}, {"min_step_r": 2}, {"x": 1}, {"breakeven_at_r": True}, "x"):
            self.assertFalse(rules_ok(bad), bad)
        self.assertEqual(clean_rules({"trail_start_r": 1.0}), None)  # a trailing stop needs its distance too
        self.assertEqual(clean_rules({"breakeven_at_r": 1, "trail_start_r": 1, "trail_distance_r": 1, "name": "x"}),
                         {"breakeven_at_r": 1.0, "trail_start_r": 1.0, "trail_distance_r": 1.0})

    def test_the_rules_of_an_instrument_follow_the_general_ones_unless_it_has_its_own(self):
        config = {"exit_management": {"enabled": True, "breakeven_at_r": None, "trail_start_r": 1.0, "trail_distance_r": 1.0,
                                       "min_step_r": 0.1,
                                       "per_symbol": {"Boom 500 Index": {"enabled": False},
                                                      "XAUUSD": {"trail_start_r": 2.0, "trail_distance_r": 0.5, "min_step_r": 0.2}}}}
        self.assertEqual(rules_for(config, "Crash 500 Index"), {"trail_start_r": 1.0, "trail_distance_r": 1.0, "min_step_r": 0.1})
        self.assertIsNone(rules_for(config, "Boom 500 Index"))
        self.assertEqual(rules_for(config, "XAUUSD"), {"trail_start_r": 2.0, "trail_distance_r": 0.5, "min_step_r": 0.2})
        config["exit_management"]["enabled"] = False
        self.assertIsNone(rules_for(config, "Crash 500 Index"))
        self.assertIsNone(rules_for({}, "XAUUSD"))


class SimulatorTests(unittest.TestCase):
    PLAN = {"stop_distance": 1.0, "reward_multiple": 2.0, "horizon_bars": 10}

    def bars(self):
        # +1.2 R first, then a fall through the original stop
        return [bar(1, open_=100.0, high=101.2, low=99.9, close=101.0),
                bar(2, open_=101.0, high=101.1, low=98.5, close=99.0)]

    def test_the_fixed_exit_loses_a_full_r_while_the_managed_ones_keep_something(self):
        fixed = resolve_trade("BUY", self.PLAN, self.bars())
        self.assertEqual((fixed["result"], fixed["r_multiple"]), ("stop", -1.0))
        trail = resolve_trade("BUY", {**self.PLAN, "manage": {"trail_start_r": 1.0, "trail_distance_r": 1.0}}, self.bars())
        self.assertAlmostEqual(trail["r_multiple"], 0.2)  # stop at 100.2, hit on the second bar
        even = resolve_trade("BUY", {**self.PLAN, "manage": {"breakeven_at_r": 1.0}}, self.bars())
        self.assertAlmostEqual(even["r_multiple"], 0.0)

    def test_a_new_stop_applies_from_the_next_bar_not_inside_the_bar_that_made_the_gain(self):
        one_bar = [bar(1, open_=100.0, high=101.5, low=99.5, close=100.0)]  # +1.5 R and back, all in one bar
        out = resolve_trade("BUY", {**self.PLAN, "manage": {"breakeven_at_r": 1.0}}, one_bar)
        self.assertIsNone(out)  # still open: the bar did not touch the original stop (99.0)

    def test_a_sell_is_managed_the_same_way_on_the_ask(self):
        sell = [bar(1, open_=100.0, high=100.1, low=98.8, close=99.0), bar(2, open_=99.0, high=101.5, low=98.9, close=101.0)]
        fixed = resolve_trade("SELL", self.PLAN, sell)
        self.assertEqual(fixed["r_multiple"], -1.0)  # stopped at 101 on the second bar
        trail = resolve_trade("SELL", {**self.PLAN, "manage": {"trail_start_r": 1.0, "trail_distance_r": 1.0}}, sell)
        self.assertAlmostEqual(trail["r_multiple"], 0.2)  # best gain 1.2 R, stop at 99.8


class ConfigTests(unittest.TestCase):
    def test_the_defaults_leave_the_real_orders_alone_and_old_saved_settings_get_the_new_ones(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            config = autopilot.get_config(store)
            self.assertFalse(config["exit_management"]["enabled"])
            self.assertEqual([r["name"] for r in config["exit_study"]["rules"]], ["be1", "trail1", "trail075"])
            store.state_set("autopilot_config", json.dumps({"exit_study": {"enabled": True, "arms": ["det:graph"],
                                                                           "horizons": [24], "rewards": [1.0]}}))
            self.assertEqual(len(autopilot.get_config(store)["exit_study"]["rules"]), 3)  # an older saved study gains the rules

    def test_settings_are_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            good = {"enabled": True, "breakeven_at_r": 1.0, "trail_start_r": 1.5, "trail_distance_r": 0.75, "min_step_r": 0.1,
                    "per_symbol": {"XAUUSD": {"enabled": False}, "Boom 500 Index": {"trail_start_r": 2.0, "trail_distance_r": 1.0}}}
            self.assertTrue(autopilot.set_config(store, {"exit_management": good}, author="t")["exit_management"]["enabled"])
            for bad in ({"enabled": "yes"}, {"trail_start_r": 1.0, "trail_distance_r": None}, {"breakeven_at_r": 0.0},
                        {"per_symbol": {"XAUUSD": {"trail_distance_r": 99}}}, {"per_symbol": []}, {"unknown": 1}):
                with self.assertRaises(ValueError, msg=str(bad)):
                    autopilot.set_config(store, {"exit_management": bad}, author="t")
            autopilot.set_config(store, {"instrument_exit": {"Drift Switch Index 30": {"reward_multiple": 0.8, "horizon_bars": 30}}},
                                 author="t")
            for bad in ({"XAUUSD": {"reward_multiple": 20}}, {"XAUUSD": {"horizon_bars": 2}}, {"XAUUSD": {"x": 1}}, {"XAUUSD": 3}):
                with self.assertRaises(ValueError, msg=str(bad)):
                    autopilot.set_config(store, {"instrument_exit": bad}, author="t")
            rules = [{"name": "a", "breakeven_at_r": 1.0}, {"name": "b", "trail_start_r": 1.0, "trail_distance_r": 0.5}]
            self.assertEqual(len(autopilot.set_config(store, {"exit_study": {"rules": rules}}, author="t")["exit_study"]["rules"]), 2)
            for bad in ([{"name": "a"}], [{"name": "A!", "breakeven_at_r": 1}], [{"name": "geree", "breakeven_at_r": 1}],
                        [{"name": "a", "breakeven_at_r": 1}, {"name": "a", "breakeven_at_r": 2}], "x", [{"breakeven_at_r": 1}]):
                with self.assertRaises(ValueError, msg=str(bad)):
                    autopilot.set_config(store, {"exit_study": {"rules": bad}}, author="t")

    def test_an_instrument_can_have_its_own_target_and_delay(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            candles = base.rising("XAUUSD")
            plain = trade_plan(candles, autopilot.get_config(store))
            self.assertEqual((plain["reward_multiple"], plain["horizon_bars"]), (2.0, 48))
            autopilot.set_config(store, {"instrument_exit": {"XAUUSD": {"reward_multiple": 1.2, "horizon_bars": 20}}}, author="t")
            own = trade_plan(candles, autopilot.get_config(store))
            self.assertEqual((own["reward_multiple"], own["horizon_bars"], own["stop_distance"]),
                             (1.2, 20, plain["stop_distance"]))  # only the target and the delay change


class TwinAndReportTests(unittest.TestCase):
    def test_every_entry_of_the_study_is_also_followed_under_each_rule_and_the_real_one(self):
        with tempfile.TemporaryDirectory() as temp:
            store, pilot, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            autopilot.set_config(store, {"symbols": ["XAUUSD"], "model_variants": ["forced"],
                                         "exit_study": {"enabled": True, "arms": ["random:coin"], "horizons": [48], "rewards": [2.0]},
                                         "exit_management": {"enabled": True, "breakeven_at_r": None, "trail_start_r": 1.0,
                                                             "trail_distance_r": 1.0}}, author="t")
            pilot.run_symbol("XAUUSD")
            twins = {d["arm"]: json.loads(d["detail"]) for d in base.decisions(store) if d["arm"].startswith("exit:")}
            self.assertEqual(set(twins), {"exit:random:coin:h48:r2", "exit:random:coin:rule:be1", "exit:random:coin:rule:trail1",
                                          "exit:random:coin:rule:trail075", "exit:random:coin:rule:geree"})
            managed = twins["exit:random:coin:rule:geree"]
            self.assertEqual(managed["plan"]["manage"], {"trail_start_r": 1.0, "trail_distance_r": 1.0})
            self.assertEqual(managed["exit"]["rule"], "geree")
            self.assertNotIn("manage", twins["exit:random:coin:h48:r2"]["plan"])  # the fixed twin stays the reference

    def _fill(self, store, fixed_centre, rule_centre, n=40, rule="trail1"):
        rnd = random.Random(7)
        at = (rep.NOW - timedelta(days=1)).isoformat()
        for i in range(n):
            cycle = f"c{i}"
            for arm, r, detail_exit in (("exit:random:coin:h48:r2", fixed_centre + rnd.uniform(-0.3, 0.3), {"horizon_bars": 48, "reward_multiple": 2.0}),
                                        (f"exit:random:coin:rule:{rule}", None, {"horizon_bars": 48, "reward_multiple": 2.0, "rule": rule})):
                if r is None:
                    r = prior + rule_centre - fixed_centre  # the same entry: the rule only shifts the result
                else:
                    prior = r
                detail = {"variant": "exit", "twin_arm": "random:coin", "exit": detail_exit}
                decision = str(uuid4())
                with store.journal.connect() as db:
                    db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?)",
                               (decision, cycle, "XAUUSD", at, "x", arm, "BUY", "resolved", json.dumps(detail)))
                    db.execute("INSERT INTO decision_outcomes VALUES(?,?,?,?,?,?,?,?,?)",
                               (decision, at, "stop" if r < 0 else "target", r, 5, 1.0, 0.5, 1.0, 1.0))

    def test_a_rule_is_read_pair_by_pair_against_the_fixed_exit_it_manages(self):
        with tempfile.TemporaryDirectory() as temp:
            from trading_pro.store import ResearchStore
            store = ResearchStore(f"{temp}/t.db")
            self._fill(store, -0.1, 0.3)
            table = autopilot_stats.exit_performance(store)["arms"]["random:coin"]["variants"]
            row = next(v for v in table if v["rule"] == "trail1")
            fixed = next(v for v in table if v["baseline"])
            self.assertEqual(fixed["rule"], "")
            self.assertAlmostEqual(row["paired_vs_baseline"]["difference"], 0.4, places=2)
            self.assertTrue(row["paired_vs_baseline"]["clearly_better"])
            report = weekly_report.build_report(store, days=7, now=rep.NOW)
            choice = report["verdicts"]["exit"]["random:coin"]
            self.assertEqual((choice["verdict"], choice["rule"]), ("changer", "trail1"))
            self.assertIn("gérer le stop avec la règle « trail1 »", report["verdicts"]["summary"][2])
            self.assertIn("| trail1 |", report["markdown"])
            self.assertIn("| fixe |", report["markdown"])


class StubExecutor:
    def __init__(self, status="moved"):
        self.status, self.calls = status, []

    def move_stops(self, store, moves):
        self.calls.append(moves)
        return [{"ticket": m["ticket"], "status": self.status} for m in moves]


class PilotManageTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store, self.pilot, _ = base.build(self.folder.name, {"XAUUSD": base.rising("XAUUSD")})
        self.stub = StubExecutor()
        self.pilot.executor = self.stub
        autopilot.set_config(self.store, {"exit_management": {"enabled": True, "breakeven_at_r": 0.5, "trail_start_r": 1.0,
                                                              "trail_distance_r": 1.0}}, author="t")
        self.store.record_order(decision_id="o1", symbol="XAUUSD", arm="forced:director", side="BUY", state="open",
                                opened_at=base.NOW, volume=0.1, position_ticket=555, entry=2000.0, stop_loss=1997.0,
                                take_profit=2006.0)

    def position(self, price, sl=1997.0):
        return {"ticket": 555, "symbol": "XAUUSD", "side": "BUY", "price_open": 2000.0, "price_current": price, "sl": sl, "tp": 2006.0}

    def test_the_stop_follows_the_best_gain_and_a_pullback_never_loosens_it(self):
        moves = self.pilot.manage_exits([self.position(2003.6)])  # +1.2 R
        self.assertEqual(self.stub.calls[0][0]["new_sl"], 2000.6)
        self.assertEqual(self.stub.calls[0][0]["peak_r"], 1.2)
        self.assertEqual(moves[0]["status"], "moved")
        self.assertEqual(self.pilot.manage_exits([self.position(2001.0, sl=2000.6)]), [])  # back down: the best gain is remembered
        self.pilot.manage_exits([self.position(2005.0, sl=2000.6)])  # new high, +1.67 R
        self.assertAlmostEqual(self.stub.calls[1][0]["new_sl"], 2002.0)
        self.assertEqual(len(self.stub.calls), 2)

    def test_small_improvements_are_not_sent(self):
        self.pilot.manage_exits([self.position(2003.6)])
        self.pilot.manage_exits([self.position(2003.7, sl=2000.6)])  # the stop would move by 0.1, less than 0.1 R (0.3)
        self.assertEqual(len(self.stub.calls), 1)

    def test_nothing_happens_when_off_for_the_instrument_or_for_a_grid_position(self):
        autopilot.set_config(self.store, {"exit_management": {"enabled": False}}, author="t")
        self.assertEqual(self.pilot.manage_exits([self.position(2005.0)]), [])
        autopilot.set_config(self.store, {"exit_management": {"enabled": True, "per_symbol": {"XAUUSD": {"enabled": False}}}}, author="t")
        self.assertEqual(self.pilot.manage_exits([self.position(2005.0)]), [])
        autopilot.set_config(self.store, {"exit_management": {"per_symbol": {}}}, author="t")
        self.store.record_order(decision_id="b1", symbol="XAUUSD", arm="x", side="BUY", state="open", opened_at=base.NOW, volume=0.1,
                                position_ticket=556, entry=2000.0, stop_loss=1997.0, take_profit=2006.0, basket_id="B")
        member = {**self.position(2005.0), "ticket": 556}
        self.store.close_order("o1", state="closed", profit=1.0, reason="x", now=base.NOW)
        self.assertEqual(self.pilot.manage_exits([member]), [])  # a grid cycle closes as a whole, its positions keep their stops
        self.assertEqual(self.stub.calls, [])

    def test_a_refusal_is_retried_later_and_a_moved_stop_is_remembered_for_the_close_reason(self):
        self.stub.status = "refused"
        self.pilot.manage_exits([self.position(2005.0)])
        self.assertEqual(self.pilot.manage_exits([self.position(2005.0)]), [])  # waits before asking the broker again
        self.assertEqual(len(self.stub.calls), 1)
        self.assertIsNone(self.store.state_get("exit_moved:555"))
        self.store.state_set("exit_retry:555", "")  # the wait is over
        self.stub.status = "moved"
        self.pilot.manage_exits([self.position(2005.0)])
        self.assertEqual(self.store.state_get("exit_moved:555"), "1")


class BrokerMoveTests(ex.Base):
    class Fake(ex.AutoMT5):
        def order_send(self, request):
            if request.get("action") == 2:  # TRADE_ACTION_SLTP
                self.sent.append(request)
                for p in self.positions:
                    if p.ticket == request["position"]:
                        p.sl = request["sl"]
                        p.tp = request["tp"]
                return NS(retcode=10009, order=0, deal=0, volume=0)
            return super().order_send(request)

    def fake(self, *, long=True, sl=1997.0, tp=2006.0, **kw):
        fake = self.Fake(**kw)
        fake.positions = [NS(ticket=555, type=0 if long else 1, volume=0.1, price_open=2000.0, sl=sl, tp=tp, profit=0.0,
                             magic=MAGIC, symbol="XAUUSD")]
        return fake

    def move(self, fake, new_sl, side="BUY"):
        return self.executor(fake).move_stops(self.store, [{"ticket": 555, "symbol": "XAUUSD", "side": side, "new_sl": new_sl, "peak_r": 1.2}])[0]

    def test_a_stop_is_tightened_at_the_broker_and_the_target_is_left_alone(self):
        fake = self.fake()
        result = self.move(fake, 1999.0)
        self.assertEqual(result["status"], "moved")
        request = fake.sent[-1]
        self.assertEqual((request["action"], request["position"], request["sl"], request["tp"], request["magic"]), (2, 555, 1999.0, 2006.0, MAGIC))
        self.assertEqual(fake.positions[0].sl, 1999.0)
        self.assertIn("autopilot.stop_moved", self.kinds())
        self.assertEqual(fake.calls[-1], "shutdown")

    def test_the_stop_stays_outside_the_broker_minimum_distance(self):
        fake = self.fake()
        result = self.move(fake, 2000.1)  # above the price minus the minimum (20 points x 1.5 + the spread): clamped
        self.assertEqual(result["status"], "moved")
        self.assertAlmostEqual(result["new_sl"], 1999.41, places=2)

    def test_a_stop_is_never_loosened_and_a_too_close_one_waits(self):
        self.assertEqual(self.move(self.fake(sl=1999.0), 1998.0)["status"], "not_tighter")
        fake = self.fake(sl=1999.5)  # already tighter than the broker allows a new stop to be
        self.assertEqual(self.move(fake, 2000.1)["status"], "not_tighter")
        self.assertEqual([r for r in fake.sent if r.get("action") == 2], [])

    def test_a_sell_stop_comes_down(self):
        fake = self.fake(long=False, sl=2003.0, tp=1994.0)
        result = self.move(fake, 2001.0, side="SELL")
        self.assertEqual((result["status"], fake.positions[0].sl), ("moved", 2001.0))

    def test_a_broker_refusal_keeps_the_old_stop_and_never_arms_the_emergency_stop(self):
        fake = self.fake(check_code=10016)
        self.assertEqual(self.move(fake, 1999.0)["status"], "refused")
        self.assertEqual(fake.positions[0].sl, 1997.0)
        self.assertFalse(self.store.killed())
        self.assertIn("autopilot.stop_move_failed", self.kinds())

    def test_a_position_that_is_gone_or_unprotected_is_left_to_the_follow_up(self):
        self.assertEqual(self.move(self.fake(), 1999.0)["status"], "moved")
        fake = self.fake()
        fake.positions = []
        self.assertEqual(self.move(fake, 1999.0)["status"], "not_open")
        self.assertEqual(self.move(self.fake(sl=0.0), 1999.0)["status"], "unprotected")

    def target(self, fake, new_tp, side="BUY"):
        return self.executor(fake).set_targets(self.store, [{"ticket": 555, "symbol": "XAUUSD", "side": side, "new_tp": new_tp}])[0]

    def test_the_target_of_a_grid_member_is_brought_to_the_broker_and_the_stop_is_left_alone(self):
        fake = self.fake()
        result = self.target(fake, 2003.0)
        self.assertEqual((result["status"], result["new_tp"]), ("set", 2003.0))
        request = fake.sent[-1]
        self.assertEqual((request["action"], request["position"], request["sl"], request["tp"]), (2, 555, 1997.0, 2003.0))
        self.assertEqual((fake.positions[0].sl, fake.positions[0].tp), (1997.0, 2003.0))
        self.assertEqual(fake.calls[-1], "shutdown")
        sell = self.fake(long=False, sl=2003.0, tp=1994.0)
        self.assertEqual((self.target(sell, 1997.0, side="SELL")["status"], sell.positions[0].tp), ("set", 1997.0))

    def test_a_target_too_close_to_the_quote_or_already_in_place_is_not_sent(self):
        fake = self.fake()
        self.assertEqual(self.target(fake, 2000.2)["status"], "too_close")    # inside the broker minimum distance: the market close takes over
        self.assertEqual(self.target(fake, 2000.4)["status"], "set")          # just outside it (the spread is not added to the minimum)
        self.assertEqual(self.target(self.fake(), 2006.0)["status"], "unchanged")
        self.assertEqual([r for r in self.fake().sent if r.get("action") == 2], [])
        sell = self.fake(long=False, sl=2003.0, tp=1994.0)
        self.assertEqual(self.target(sell, 2000.2, side="SELL")["status"], "too_close")
        self.assertEqual(sell.positions[0].tp, 1994.0)

    def test_a_refused_target_keeps_the_old_one_and_a_missing_or_unprotected_position_is_left_alone(self):
        fake = self.fake(check_code=10016)
        self.assertEqual(self.target(fake, 2003.0)["status"], "refused")
        self.assertEqual(fake.positions[0].tp, 2006.0)
        self.assertFalse(self.store.killed())
        self.assertIn("autopilot.target_set_failed", self.kinds())
        gone = self.fake()
        gone.positions = []
        self.assertEqual(self.target(gone, 2003.0)["status"], "not_open")
        self.assertEqual(self.target(self.fake(sl=0.0), 2003.0)["status"], "unprotected")

    def test_the_close_reason_says_when_the_stop_had_been_moved(self):
        fake = self.Fake()
        self.send(fake)
        row = self.order()
        self.store.state_set(f"exit_moved:{row['position_ticket']}", "1")
        fake.positions = []
        fake.position_deals[row["position_ticket"]] = [NS(entry=1, reason=4, profit=12.5, commission=0.0, swap=0.0, fee=0.0)]
        self.executor(fake).reconcile(self.store, now=ex.utcnow())
        self.assertEqual((self.order()["state"], self.order()["close_reason"]), ("closed", "stop suiveur"))


if __name__ == "__main__":
    unittest.main()

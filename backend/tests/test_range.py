import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import test_autopilot as base
from trading_pro import autopilot, range_scalp as R
from trading_pro.autopilot_range import range_status
from trading_pro.market import Candle

UTC = timezone.utc
STEP = R.STEP


def at(hour, minute=0, day=2):
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)  # 2 Dec 2026 is a Wednesday


def bar(closed, o, h, l, c, spread=0.0):
    return R.Bar(closed - STEP, closed, o, h, l, c, spread)


def flat(start, n, lo=100.0, hi=101.0):
    """n quiet bars closing every five minutes from ``start`` (the first closes at start + 5 min)."""
    return [bar(start + STEP * (k + 1), (lo + hi) / 2, hi, lo, (lo + hi) / 2) for k in range(n)]


SPEC = R.symbol_spec(R.range_config({"per_symbol": {"XAUUSD": {"width_atr": [0.1, 50], "min_stop": 0.05, "min_net_rr": 0.04}}}), "XAUUSD")
FIXED = R.symbol_spec(R.range_config({"per_symbol": {"Wall Street 30": {"width_atr": [0.1, 50], "min_stop": 0.05}}}), "Wall Street 30")
CONFIG = R.range_config({})


def run(spec, scenario, bars, medians=None, filter_on=True, state=None):
    state = state or R.new_state()
    signals, events = [], []
    for i in range(len(bars)):
        signal, ev = R.feed(state, spec, scenario, bars, i, medians or {}, filter_on)
        events += [(bars[i].close_t, e["kind"], e["reason"]) for e in ev]
        if signal:
            signals.append((i, signal))
    return signals, events, state


class ReturnScenarioTests(unittest.TestCase):
    def quiet(self):
        return flat(at(1, 0), 30)                        # 01:05 ... 03:30

    def test_a_cross_of_the_low_followed_by_a_close_inside_is_a_buy_back_to_the_middle(self):
        bars = self.quiet()
        bars.append(bar(at(3, 35), 100.5, 100.8, 99.2, 100.4))   # pierces the low, closes inside
        signals, events, _ = run(SPEC, "return", bars)
        self.assertEqual(len(signals), 1)
        index, signal = signals[0]
        self.assertEqual(index, len(bars) - 1)
        self.assertEqual((signal["side"], signal["lo"], signal["hi"], signal["mid"], signal["extreme"]), ("BUY", 100.0, 101.0, 100.5, 99.2))

    def test_a_cross_of_the_high_followed_by_a_close_inside_is_a_sell(self):
        bars = self.quiet()
        bars.append(bar(at(3, 35), 100.5, 101.9, 100.2, 100.6))
        signals, _, _ = run(SPEC, "return", bars)
        self.assertEqual((signals[0][1]["side"], signals[0][1]["extreme"]), ("SELL", 101.9))

    def test_the_close_back_inside_may_come_a_bar_later_until_the_validity_ends(self):
        bars = self.quiet()
        bars.append(bar(at(3, 35), 100.5, 100.6, 99.0, 99.3))    # break, still outside
        bars.append(bar(at(3, 40), 99.3, 99.6, 98.8, 99.2))      # lower extreme, still outside
        bars.append(bar(at(3, 45), 99.2, 100.4, 99.1, 100.3))    # back inside
        signals, _, _ = run(SPEC, "return", bars)
        self.assertEqual(len(signals), 1)
        self.assertEqual((signals[0][0], signals[0][1]["extreme"]), (len(bars) - 1, 98.8))   # the extreme of the whole excursion

    def test_a_signal_that_waits_longer_than_its_validity_is_cancelled(self):
        bars = self.quiet()
        for k in range(4):                                       # break and three more bars outside: 15 minutes
            bars.append(bar(at(3, 35) + STEP * k, 99.3, 99.5, 98.9, 99.2))
        bars.append(bar(at(3, 55), 99.2, 100.4, 99.1, 100.3))
        signals, events, _ = run(SPEC, "return", bars)
        self.assertEqual(signals, [])
        self.assertIn("délai de validité dépassé", [e[2] for e in events])

    def test_both_bounds_crossed_cancels_the_setup(self):
        bars = self.quiet()
        bars.append(bar(at(3, 35), 100.5, 101.6, 99.4, 100.5))   # one bar crosses both bounds
        signals, events, _ = run(SPEC, "return", bars)
        self.assertEqual(signals, [])
        self.assertEqual(events[-1][1:], ("cancelled", "les deux bornes sont franchies"))

    def test_the_opposite_bound_before_the_confirmation_cancels_the_setup(self):
        bars = self.quiet()
        bars.append(bar(at(3, 35), 100.5, 100.6, 99.0, 99.2))    # low crossed, outside
        bars.append(bar(at(3, 40), 99.2, 101.5, 99.1, 101.2))    # now the high is crossed too
        signals, events, _ = run(SPEC, "return", bars)
        self.assertEqual(signals, [])
        self.assertEqual(events[-1][2], "la borne opposée est franchie avant la confirmation")

    def test_an_abnormally_large_bar_suspends_entries_and_a_new_range_is_awaited(self):
        bars = self.quiet()
        bars.append(bar(at(3, 35), 100.5, 100.8, 95.0, 100.4))   # a 5.8 wide bar where 1.0 is normal: it is not a quiet reintegration
        medians = {h: 1.0 for h in range(24)}
        signals, events, state = run(SPEC, "return", bars, medians, filter_on=True)
        self.assertEqual(signals, [])
        self.assertEqual(events[-1][1:], ("refused", "accélération anormale"))
        self.assertIsNotNone(state["resume_at"])
        later = flat(at(3, 35), 4)                                # nothing is taken while the new range is built...
        more = bars + later
        more.append(bar(at(3, 55), 100.5, 100.8, 99.2, 100.4))
        signals, _, _ = run(SPEC, "return", more, medians, filter_on=True)
        self.assertEqual(signals, [])
        twin, _, _ = run(SPEC, "return", bars, medians, filter_on=False)   # the twin without the filter takes it
        self.assertEqual(len(twin), 1)

    def test_nothing_is_taken_outside_the_window_or_after_the_trades_of_the_session(self):
        late = flat(at(8, 0), 30)
        late.append(bar(at(10, 35), 100.5, 100.8, 99.2, 100.4))
        self.assertEqual(run(SPEC, "return", late)[0], [])
        state = R.new_state()
        bars = self.quiet()
        run(SPEC, "return", bars, state=state)
        state["taken"] = SPEC["max_trades"]
        signal, _ = R.feed(state, SPEC, "return", bars + [bar(at(3, 35), 100.5, 100.8, 99.2, 100.4)], len(bars), {}, True)
        self.assertIsNone(signal)

    def test_a_gap_in_the_bars_forbids_a_rolling_range(self):
        bars = flat(at(1, 0), 14) + flat(at(3, 0), 14)
        bars.append(bar(at(4, 15), 100.5, 100.8, 99.2, 100.4))
        bars = bars[:len(bars) - 1] + [bar(at(4, 15) + STEP * 0, 100.5, 100.8, 99.2, 100.4)]
        signals, _, _ = run(SPEC, "return", flat(at(1, 0), 14) + [bar(at(2, 30), 100.5, 100.8, 99.2, 100.4)])
        self.assertEqual(signals, [])               # the twelve bars before it do not follow each other


class FixedRangeTests(unittest.TestCase):
    def session(self, n=24):
        """The 00:00-02:00 range: 24 bars between 100 and 110."""
        bars = []
        for k in range(n):
            closed = at(0, 5) + STEP * k
            high, low = (110.0, 105.0) if k == 3 else (105.0, 100.0) if k == 7 else (106.0, 104.0)
            bars.append(bar(closed, 105.0, high, low, 105.0))
        return bars

    def test_the_range_is_fixed_when_it_ends_and_a_return_trade_uses_its_middle(self):
        bars = self.session()
        bars.append(bar(at(2, 5), 105.0, 105.5, 104.5, 105.0))
        bars.append(bar(at(2, 10), 105.0, 105.2, 99.0, 99.6))     # below the low: break (still outside)
        bars.append(bar(at(2, 15), 99.6, 103.0, 99.3, 102.0))     # back inside
        signals, _, state = run(FIXED, "return", bars)
        self.assertEqual(len(signals), 1)
        signal = signals[0][1]
        self.assertEqual((signal["side"], signal["lo"], signal["hi"], signal["mid"], signal["extreme"]), ("BUY", 100.0, 110.0, 105.0, 99.0))
        self.assertEqual(state["fixed"], {"hi": 110.0, "lo": 100.0, "mid": 105.0})

    def test_a_session_with_missing_data_in_the_range_hours_is_discarded_once(self):
        bars = self.session(23)                                   # one bar short
        bars.append(bar(at(2, 5), 105.0, 105.5, 104.5, 105.0))
        bars.append(bar(at(2, 10), 105.0, 105.2, 99.0, 99.6))
        signals, events, _ = run(FIXED, "return", bars)
        self.assertEqual(signals, [])
        self.assertEqual([e[2] for e in events], ["données manquantes dans le créneau du range"])

    def test_a_range_wider_than_the_limits_is_discarded(self):
        narrow = R.symbol_spec(R.range_config({"per_symbol": {"Wall Street 30": {"width_atr": [0.1, 1.0]}}}), "Wall Street 30")
        bars = self.session() + [bar(at(2, 5), 105.0, 105.5, 104.5, 105.0)]
        signals, events, _ = run(narrow, "return", bars)
        self.assertEqual(events[-1][1:], ("discarded", "largeur du range hors des seuils"))

    def test_continuation_needs_a_close_outside_then_a_retest_that_closes_beyond_again(self):
        bars = self.session()
        bars.append(bar(at(2, 5), 108.0, 111.5, 107.8, 111.0))    # closes above the high (110)
        bars.append(bar(at(2, 10), 111.0, 111.4, 109.7, 110.6))   # back to the bound, closes beyond again
        signals, _, _ = run(FIXED, "continuation", bars)
        self.assertEqual(len(signals), 1)
        signal = signals[0][1]
        self.assertEqual((signal["side"], signal["level"], signal["extreme"]), ("BUY", 110.0, 109.7))

    def test_a_retest_that_closes_inside_the_range_is_a_failed_breakout(self):
        bars = self.session()
        bars.append(bar(at(2, 5), 108.0, 111.5, 107.8, 111.0))
        bars.append(bar(at(2, 10), 111.0, 111.2, 108.0, 109.0))
        signals, events, _ = run(FIXED, "continuation", bars)
        self.assertEqual(signals, [])
        self.assertEqual(events[-1][2], "le retest a clôturé dans le range")

    def test_a_retest_that_never_comes_back_to_the_bound_waits_then_expires(self):
        bars = self.session()
        bars.append(bar(at(2, 5), 108.0, 111.5, 107.8, 111.0))
        for k in range(3):
            bars.append(bar(at(2, 10) + STEP * k, 112.0, 113.0, 111.5, 112.5))
        signals, events, _ = run(FIXED, "continuation", bars)
        self.assertEqual(signals, [])
        self.assertIn("délai de validité dépassé", [e[2] for e in events])


class EntryAndExitTests(unittest.TestCase):
    signal = {"scenario": "return", "side": "BUY", "hi": 101.0, "lo": 100.0, "mid": 100.5, "extreme": 99.0, "level": 100.0}

    def plan(self, spec=SPEC, signal=None, **kw):
        values = dict(bid=99.95, ask=100.0, atr_value=1.0, equity=10000.0, realised=0.0, symbol="XAUUSD")
        values.update(kw)
        return R.plan_entry(signal or self.signal, spec, CONFIG, **values)

    def test_a_buy_enters_at_the_ask_with_the_stop_beyond_the_extreme_and_the_target_at_the_middle(self):
        plan = self.plan()
        self.assertTrue(plan["ok"])
        self.assertEqual((plan["entry"], plan["target"]), (100.0, 100.5))
        self.assertAlmostEqual(plan["stop"], 99.0 - max(0.15 * 1.0, 0.05))
        self.assertEqual(plan["lot"], 0.21)    # 25 $ of risk over a 1.15 $ stop at 100 $ per $ and per lot: 0.217, rounded DOWN to the step

    def test_the_lot_is_rounded_down_to_the_step_and_a_minimum_above_the_budget_refuses_the_trade(self):
        plan = self.plan(atr_value=1.0)
        self.assertLessEqual(plan["lot"] * plan["risk"] * SPEC["vpu"], plan["budget"] + 1e-9)
        wide = {**self.signal, "extreme": 90.0}                   # a 10 $ stop: 0.01 lot already risks 10 $... (budget 25 $) -> 0.02
        self.assertEqual(self.plan(signal=wide)["lot"], 0.02)
        free = R.symbol_spec(R.range_config({"per_symbol": {"XAUUSD": {"min_net_rr": 0.0, "min_stop": 0.05}}}), "XAUUSD")
        refused = self.plan(spec=free, signal={**self.signal, "extreme": 50.0})  # a 50 $ stop: the minimum lot risks 50 $, more than the 25 $ budget
        self.assertEqual((refused["ok"], refused["reason"]), (False, "le lot minimum dépasse le budget de risque"))

    def test_a_middle_that_is_already_reached_is_refused(self):
        refused = self.plan(bid=100.55, ask=100.6)
        self.assertEqual(refused["reason"], "le milieu du range est déjà atteint")

    def test_a_spread_that_eats_the_gain_or_a_poor_net_ratio_is_refused(self):
        self.assertEqual(self.plan(bid=99.95, ask=100.0)["ok"], True)
        wide = self.plan(bid=99.6, ask=100.2)                       # 0.6 spread against a 0.3 gain
        self.assertEqual(wide["reason"], "spread trop grand par rapport au gain visé")
        poor = self.plan(signal={**self.signal, "extreme": 50.0}, bid=99.99, ask=100.0)   # 0.5 to gain for 50 to lose
        self.assertEqual(poor["reason"], "gain net trop faible par rapport à la perte au stop")

    def test_the_session_loss_limit_stops_new_entries(self):
        self.assertEqual(self.plan(realised=-80.0)["reason"], "limite de perte de séance atteinte")   # 0.75 % of 10 000 is 75

    def test_a_stop_that_is_too_close_for_the_broker_is_refused(self):
        tight = R.symbol_spec(R.range_config({"per_symbol": {"XAUUSD": {"min_stop": 5.0}}}), "XAUUSD")
        self.assertEqual(self.plan(spec=tight)["reason"], "stop trop proche ou mal placé")

    def test_continuation_uses_a_multiple_of_the_stop_distance_as_the_target(self):
        signal = {**self.signal, "scenario": "continuation", "extreme": 99.0}
        plan = self.plan(signal=signal, spec=R.symbol_spec(R.range_config({"per_symbol": {"XAUUSD": {"min_net_rr": 0.5, "continuation_rr": 1.5, "min_stop": 0.05}}}), "XAUUSD"))
        self.assertTrue(plan["ok"])
        self.assertAlmostEqual(plan["reward"], 1.5 * plan["risk"])

    def trade(self, side="BUY", entry=100.0, stop=99.0, target=101.0):
        return {"side": side, "entry": entry, "stop": stop, "target": target, "lot": 0.1, "risk": abs(entry - stop), "entered_at": at(3, 0)}

    def point(self, minute, bid_lo, bid_hi, spread=0.2):
        return (at(3, minute), bid_lo, bid_hi, bid_lo + spread, bid_hi + spread, bid_hi, bid_hi + spread)

    def walk(self, trade, points, **kw):
        return R.walk(trade, points, deadline=kw.get("deadline", at(3, 15)), hard_end=kw.get("hard_end", at(8, 0)))

    def test_a_long_trade_leaves_at_the_bid_and_the_stop_wins_a_tie(self):
        result = self.walk(self.trade(), [self.point(1, 99.5, 100.4), self.point(2, 98.5, 101.5)])   # both inside one point
        self.assertEqual((result["reason"], result["exit"]), ("stop", 99.0))

    def test_a_short_trade_leaves_at_the_ask(self):
        trade = self.trade("SELL", entry=100.0, stop=101.0, target=99.0)
        result = self.walk(trade, [self.point(1, 98.4, 99.2, spread=0.2)])      # ask low = 98.6: the target 99.0 is touched
        self.assertEqual((result["reason"], result["exit"]), ("objectif", 99.0))
        trade = self.trade("SELL", entry=100.0, stop=101.0, target=99.0)
        result = self.walk(trade, [self.point(1, 100.5, 100.9, spread=0.2)])    # the ask reaches 101.1: stopped although the bid did not
        self.assertEqual(result["reason"], "stop")

    def test_a_trade_ends_at_its_maximum_duration_and_at_the_end_of_the_session(self):
        result = self.walk(self.trade(), [self.point(5, 99.6, 100.5), self.point(16, 99.7, 100.6)])
        self.assertEqual((result["reason"], result["at"]), ("durée maximale", at(3, 16)))
        result = self.walk(self.trade(), [self.point(5, 99.6, 100.5)], hard_end=at(3, 5))
        self.assertEqual(result["reason"], "fin de session")

    def test_points_before_the_entry_or_already_seen_are_ignored_and_the_excursion_is_kept(self):
        trade = self.trade()
        self.assertIsNone(R.walk(trade, [(at(2, 59), 50.0, 60.0, 50.0, 60.0, 55.0, 55.0)], deadline=at(3, 15), hard_end=at(8, 0)))
        self.assertIsNone(self.walk(trade, [self.point(1, 99.4, 100.6)]))
        self.assertAlmostEqual(trade["mfe"], 0.6)
        self.assertAlmostEqual(trade["mae"], 0.6)
        self.assertIsNone(self.walk(trade, [self.point(1, 10.0, 200.0)]))      # the same minute again: not counted twice

    def test_money_and_r_are_net_of_the_commission(self):
        trade = {**self.trade(), "lot": 0.2}
        done = R.settle(trade, {"exit": 101.0}, SPEC, {**CONFIG, "commission_per_lot": 5.0})
        self.assertAlmostEqual(done["money"], 1.0 * 0.2 * 100 - 5.0 * 0.2)
        self.assertAlmostEqual(done["r"], 1.0)
        lost = R.settle({**trade, "side": "SELL"}, {"exit": 101.0}, SPEC, CONFIG)
        self.assertAlmostEqual(lost["money"], -20.0)

    def test_the_session_ends_at_the_close_of_its_signal_window(self):
        self.assertEqual(R.session_end(at(3, 0), SPEC), at(8, 0))
        self.assertEqual(R.session_end(at(3, 0), FIXED), at(6, 0))

    def test_the_stats_give_the_drawdown_of_the_cumulated_money(self):
        s = R.stats([{"money": 10.0}, {"money": -30.0}, {"money": -5.0}, {"money": 50.0}])
        self.assertEqual((s["trades"], s["net"], s["max_drawdown"], s["win_rate"]), (4, 25.0, 35.0, 0.5))
        self.assertEqual(R.stats([])["trades"], 0)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store, self.pilot, _ = base.build(self.folder.name, {})

    def test_the_defaults_are_simulation_only_for_gold_and_wall_street_30(self):
        config = autopilot.get_config(self.store)["range"]
        self.assertTrue(config["simulate"])
        self.assertEqual(config["symbols"], ["XAUUSD", "Wall Street 30"])
        self.assertEqual(R.symbol_spec(config, "Wall Street 30")["scenarios"], ["return", "continuation"])
        self.assertEqual(R.symbol_spec(config, "XAUUSD")["scenarios"], ["return"])

    def test_a_setting_can_be_changed_and_the_rest_is_kept(self):
        autopilot.set_config(self.store, {"range": {"risk_per_trade_pct": 0.5, "per_symbol": {"XAUUSD": {"max_trades": 1}}}}, author="t")
        autopilot.set_config(self.store, {"range": {"per_symbol": {"Wall Street 30": {"max_trades": 2}}}}, author="t")
        config = autopilot.get_config(self.store)["range"]
        self.assertEqual(config["risk_per_trade_pct"], 0.5)
        self.assertEqual(R.symbol_spec(config, "XAUUSD")["max_trades"], 1)
        self.assertEqual(R.symbol_spec(config, "Wall Street 30")["max_trades"], 2)

    def test_a_bad_value_is_refused_with_the_name_of_the_field(self):
        for patch, word in (({"risk_per_trade_pct": 50}, "risk_per_trade_pct"), ({"per_symbol": {"XAUUSD": {"max_minutes": 1}}}, "max_minutes"),
                            ({"per_symbol": {"XAUUSD": {"scenarios": ["x"]}}}, "scenarios"), ({"symbols": "XAUUSD"}, "symbols")):
            with self.assertRaises(ValueError) as caught:
                autopilot.set_config(self.store, {"range": patch}, author="t")
            self.assertIn(word, str(caught.exception))


def candle5(symbol, closed, o, h, l, c, spread=0.17):
    return Candle(symbol, closed - STEP, closed, o, h, l, c, c, c + spread, "TestBroker", 100)


def candle1(symbol, closed, o, h, l, c, spread=0.17):
    return Candle(symbol, closed - timedelta(minutes=1), closed, o, h, l, c, c, c + spread, "TestBroker", 10)


class EngineTests(unittest.TestCase):
    """The engine on a synthetic gold session: it must open one simulated trade, follow it and journal everything, with no order."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.now = {"t": at(3, 35) + timedelta(seconds=10)}
        history = []                                           # ten days of quiet bars (a median bar is 1.0 wide) ending 03:30
        end = at(3, 30)
        for k in range(3000):
            closed = end - STEP * (2999 - k)
            history.append(candle5("XAUUSD", closed, 100.5, 101.0, 100.0, 100.5))
        self.m5 = history + [candle5("XAUUSD", at(3, 35), 100.5, 100.8, 99.2, 100.4)]    # the reintegration bar
        self.m1 = [candle1("XAUUSD", at(3, 35), 99.6, 99.7, 99.5, 99.6)]              # entry quote: bid 99.6, ask 99.77
        self.store, self.pilot, _ = base.build(self.folder.name, {}, calendar=lambda: Calm(), clock=lambda: self.now["t"])
        self.pilot.fetch = lambda symbol, timeframe, count: ((self.m1 if timeframe == "M1" else self.m5)[-count:], {})
        autopilot.set_config(self.store, {"range": {"symbols": ["XAUUSD"], "per_symbol": {"XAUUSD": {"width_atr": [0.1, 50], "min_stop": 0.05, "min_net_rr": 0.1}}}},
                             author="t")
        self.engine = self.pilot.range_engine()

    def tick(self, seconds=30):
        self.now["t"] += timedelta(seconds=seconds)
        self.engine._last = None
        self.engine.tick()

    def state(self, variant="on"):
        return json.loads(self.store.state_get(f"range:XAUUSD:return:{variant}"))

    def test_a_confirmed_setup_opens_a_simulated_trade_at_the_quote_and_both_twins_take_it(self):
        self.engine._last = None
        self.engine.tick()
        for variant in ("on", "off"):
            trade = self.state(variant)["trade"]
            self.assertIsNotNone(trade, variant)
            self.assertEqual((trade["side"], trade["rank"]), ("BUY", 1))
            self.assertAlmostEqual(trade["entry"], 99.77)             # the ask of the one-minute bar that closed with the setup
            self.assertAlmostEqual(trade["target"], 100.5)             # the middle of the range
            self.assertLess(trade["stop"], 99.2)                       # beyond the extreme of the excursion
        signals = self.store.range_signals()
        self.assertEqual(sorted(s["status"] for s in signals), ["accepté", "accepté"])
        self.assertEqual(self.store.open_orders(), [])                 # nothing real: the module has no way to send an order
        self.assertEqual(self.store.range_trades(), [])

    def test_the_trade_is_followed_on_the_one_minute_bars_and_recorded_when_the_objective_is_touched(self):
        self.engine.tick()
        self.m1.append(candle1("XAUUSD", at(3, 36), 100.0, 100.3, 99.9, 100.2))
        self.tick()
        self.assertIsNotNone(self.state()["trade"])                    # still open
        self.m1.append(candle1("XAUUSD", at(3, 37), 100.2, 100.7, 100.1, 100.6))
        self.tick()
        rows = self.store.range_trades()
        self.assertEqual(sorted(r["variant"] for r in rows), ["off", "on"])
        row = [r for r in rows if r["variant"] == "on"][0]
        self.assertEqual((row["reason"], row["scenario"], row["rank"], row["side"], row["hour"]), ("objectif", "return", 1, "BUY", 3))
        self.assertGreater(row["money"], 0)
        self.assertAlmostEqual(row["points"], 100.5 - 99.77, places=4)
        self.assertIsNone(self.state()["trade"])
        status = range_status(self.store, autopilot.get_config(self.store))
        gold = status["symbols"][0]["versions"][0]
        self.assertEqual((gold["trades"], gold["first_trade_only"]["trades"], gold["reentries"]["trades"]), (1, 1, 0))
        self.assertEqual(status["real_orders"], 0)

    def test_every_pass_leaves_a_trace_that_says_what_it_did_or_why_it_did_nothing(self):
        self.engine.tick()
        trace = json.loads(self.store.state_get("range:last_pass"))
        self.assertEqual(trace["symbols"], {"XAUUSD": "ok"})
        self.assertIn("last_pass", range_status(self.store, autopilot.get_config(self.store)))

    def test_a_trade_that_can_no_longer_be_followed_is_closed_and_recorded_not_lost(self):
        self.engine.tick()
        self.assertIsNotNone(self.state()["trade"])
        # the pilot was away for hours: no one-minute bar after the entry is left to follow the trade with
        self.now["t"] = at(5, 0) + timedelta(seconds=10)
        self.engine._last = None
        self.engine.tick()
        rows = self.store.range_trades()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["reason"].startswith("données manquantes") for r in rows))
        self.assertIsNone(self.state()["trade"])

    def test_a_stale_confirmation_is_refused_not_entered_late(self):
        self.now["t"] = at(3, 35) + timedelta(minutes=10)               # the pilot was stopped and just came back
        self.m1.append(candle1("XAUUSD", at(3, 45), 100.0, 100.1, 99.9, 100.0))
        self.engine.tick()
        self.assertIsNone(self.state()["trade"])
        self.assertTrue(any("trop ancienne" in s["reason"] for s in self.store.range_signals()))

    def test_an_announcement_blocks_the_entry_and_the_reason_is_journaled(self):
        class Soon(Calm):
            def halt_reason(self, when, strict=False):
                return "annonce américaine"
        self.pilot.calendar_loader = lambda: Soon()
        self.engine.tick()
        self.assertIsNone(self.state()["trade"])
        refused = self.store.range_signals()[0]
        self.assertEqual(refused["status"], "refusé")
        self.assertIn("veille économique", refused["reason"])

    def test_nothing_is_fetched_outside_the_window_and_the_switch_turns_the_module_off(self):
        calls = []
        self.pilot.fetch = lambda *a: calls.append(a) or ([], {})
        self.now["t"] = at(14, 0)
        self.engine._last = None
        self.engine.tick()
        self.assertEqual(calls, [])
        self.assertEqual(json.loads(self.store.state_get("range:last_pass"))["symbols"], {"XAUUSD": "hors fenêtre"})
        autopilot.set_config(self.store, {"range": {"simulate": False}}, author="t")
        self.now["t"] = at(3, 40)
        self.engine._last = None
        self.engine.tick()
        self.assertEqual(calls, [])


class Calm:
    def halt_reason(self, when, strict=False):
        return None

    def upcoming(self, when, limit):
        return []


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import test_autopilot as base
import test_autopilot_exec as ex
from trading_pro import autopilot, grid as G
from trading_pro.autopilot_grid import GridEngine, grid_status
from trading_pro.broker import MAGIC
from trading_pro.core import Limits, utcnow

GRID = dict(G.DEFAULT_GRID)
UTC = timezone.utc


def at(day, hour, minute=0, second=0):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=UTC)  # 2 Dec 2026 is a Wednesday


class PureTests(unittest.TestCase):
    def test_the_broker_target_is_the_price_where_everything_together_gains_the_minimum_and_never_less(self):
        entries = [(4000.0, 0.4), (3999.0, 0.4), (3998.5, 0.2)]
        for side in ("BUY", "SELL"):
            price = G.target_price(side, entries, 100.0, 10.0, 0.01)
            bid, ask = (price, price + 0.3) if side == "BUY" else (price - 0.3, price)
            gain = G.floating(side, entries, bid, ask, 100.0)
            self.assertGreaterEqual(gain, 10.0 - 1e-6, side)                  # the gain at the target is never below the wanted one
            self.assertLess(gain, 10.0 + 1.0 * 100.0 * 0.01 + 1e-6, side)     # and at most one tick above it
            self.assertAlmostEqual(price, round(price, 2), places=9)         # on the tick
        self.assertGreater(G.target_price("BUY", entries, 100.0, 10.0, 0.01), 3999.3)   # above the average entry (3999.3) for a BUY ...
        self.assertLess(G.target_price("SELL", entries, 100.0, 10.0, 0.01), 3999.3)     # ... below it for a SELL
        self.assertAlmostEqual(G.target_price("BUY", [(100.0, 1.0)], 1.0, 0.0, 0.5), 100.5)   # no minimum gain: one tick beyond
        self.assertIsNone(G.target_price("BUY", [], 100.0, 10.0, 0.01))
        self.assertIsNone(G.target_price("BUY", entries, 0.0, 10.0, 0.01))

    def test_lots_follow_the_capital_table_and_every_part_can_be_changed(self):
        self.assertEqual([G.lot_for(e, GRID) for e in (500, 1000, 1499, 1500, 2000, 4000, 10000, 50000)],
                         [0.02, 0.02, 0.02, 0.03, 0.04, 0.08, 0.2, 0.2])  # the last is capped at 0.20 per position
        self.assertEqual(G.lot_for(2000, {**GRID, "lot_multiplier": 2.0}), 0.08)
        self.assertEqual(G.lot_for(2000, {**GRID, "lot_max": 0.03}), 0.03)
        self.assertEqual(G.lot_for(2000, {**GRID, "fixed_lot": 0.5}), 0.5)
        self.assertEqual(G.lot_for(2000, {**GRID, "lot_base": 0.05, "lot_per_capital": 0.02}), 0.09)

    def test_the_minimum_gain_and_the_target_of_the_day_can_be_a_share_or_an_amount(self):
        self.assertAlmostEqual(G.min_gain_money({**GRID, "min_gain_pct": 0.001, "min_gain_usd": None}, 10000), 10.0)
        self.assertEqual(G.min_gain_money({**GRID, "min_gain_pct": None, "min_gain_usd": 3}, 10000), 3)
        self.assertEqual(G.min_gain_money({**GRID, "min_gain_pct": 0.001, "min_gain_usd": 30}, 10000), 30)  # the larger
        self.assertEqual(G.min_gain_money({**GRID, "min_gain_pct": None, "min_gain_usd": None}, 10000), 0.0)
        self.assertAlmostEqual(G.day_target_money({**GRID, "day_target_pct": 0.005, "day_target_usd": None}, 10000), 50.0)
        self.assertEqual(G.day_target_money({**GRID, "day_target_pct": 0.005, "day_target_usd": 20}, 10000), 20)  # first reached
        self.assertEqual(G.day_target_money({**GRID, "day_target_pct": None, "day_target_usd": 1000}, 10000), 1000)
        self.assertIsNone(G.day_target_money({**GRID, "day_target_pct": None, "day_target_usd": None}, 10000))

    def test_the_window_is_read_on_the_paris_clock_winter_and_summer(self):
        self.assertEqual(G.paris_offset_hours(datetime(2026, 12, 2, 12, tzinfo=UTC)), 1)
        self.assertEqual(G.paris_offset_hours(datetime(2026, 7, 2, 12, tzinfo=UTC)), 2)
        self.assertEqual(G.paris_offset_hours(datetime(2026, 3, 29, 0, 59, tzinfo=UTC)), 1)   # the change: last Sunday of March, 01:00 UTC
        self.assertEqual(G.paris_offset_hours(datetime(2026, 3, 29, 1, 0, tzinfo=UTC)), 2)
        self.assertEqual(G.paris_offset_hours(datetime(2026, 10, 25, 0, 59, tzinfo=UTC)), 2)  # and back: last Sunday of October
        self.assertEqual(G.paris_offset_hours(datetime(2026, 10, 25, 1, 0, tzinfo=UTC)), 1)
        winter = lambda h, m=0: G.session(at(2, h, m), GRID)
        self.assertFalse(G.session(at(1, 23, 59), GRID)["allow_new"])       # 00:59 Paris: not yet
        self.assertTrue(winter(0, 0)["allow_new"])                          # 00:00 UTC = 01:00 Paris: the window opens
        self.assertTrue(winter(7, 59)["allow_new"])
        self.assertFalse(winter(8, 0)["allow_new"])                         # 09:00 Paris: no new cycle or position
        self.assertTrue(winter(8, 0)["hold_ok"])                            # but an open cycle may live on ...
        self.assertTrue(winter(11, 59)["hold_ok"])
        self.assertFalse(winter(12, 0)["hold_ok"])                          # ... until 13:00 Paris
        summer = G.session(datetime(2026, 7, 1, 22, 59, tzinfo=UTC), GRID)  # 00:59 Paris (summer): not open yet
        self.assertFalse(summer["allow_new"])
        self.assertTrue(G.session(datetime(2026, 7, 1, 23, 0, tzinfo=UTC), GRID)["allow_new"])  # 01:00 Paris
        saturday = G.session(datetime(2026, 12, 5, 3, 0, tzinfo=UTC), GRID)
        self.assertFalse(saturday["allow_new"])                             # weekdays only by default

    def test_the_emergency_stop_is_the_price_where_everything_together_loses_the_global_stop(self):
        entries = [(4000.0, 0.2), (3994.0, 0.2)]
        stop = G.emergency_stop("BUY", entries, 100.0, 1500.0)
        self.assertAlmostEqual(G.floating("BUY", entries, stop, stop + 0.3, 100.0), -1500.0, places=4)
        sell = [(4000.0, 0.1), (4006.0, 0.1), (4012.0, 0.1)]
        stop = G.emergency_stop("SELL", sell, 100.0, 900.0)
        self.assertAlmostEqual(G.floating("SELL", sell, stop - 0.3, stop, 100.0), -900.0, places=4)
        # a position added later brings the common stop closer: it can only be tightened
        self.assertLess(G.emergency_stop("SELL", sell, 100.0, 900.0), G.emergency_stop("SELL", sell[:2], 100.0, 900.0))
        self.assertGreater(G.emergency_stop("BUY", entries, 100.0, 1500.0), G.emergency_stop("BUY", entries[:1], 100.0, 1500.0))

    def test_the_broker_side_stop_and_target_stay_above_zero_for_a_small_lot_on_a_cheap_instrument(self):
        self.assertEqual(G.safe_distance(4000.0, 40.0), 40.0)                      # a normal case is left alone
        self.assertEqual(G.safe_distance(2600.0, 3090.0), 1300.0)                  # the global stop would lie below zero: kept inside the price
        self.assertEqual(G.far_reward(4000.0, 40.0), 20.0)
        far = G.far_reward(2600.0, 1300.0)
        self.assertAlmostEqual(2600.0 - far * 1300.0, 2600.0 * 0.6)               # a SELL target stays positive
        self.assertEqual(G.far_reward(100.0, 0.0), 20.0)

    def test_the_risk_cap_of_the_grids_covers_every_ticked_instrument_unless_the_operator_sets_it(self):
        one = {**GRID, "symbols": ["XAUUSD"], "stop_global_pct": 0.15}
        two = {**GRID, "symbols": ["Boom 500 Index", "Crash 500 Index"], "stop_global_pct": 0.2}
        self.assertAlmostEqual(G.open_risk_cap(one), 0.235)                          # 15 % x 1.5 + 1 %
        self.assertAlmostEqual(G.open_risk_cap(two), 0.61)                           # both at their 20 % stop, with the spike margin
        self.assertEqual(G.open_risk_cap({**two, "max_open_risk_pct": 0.9}), 0.9)    # the operator's own cap wins
        self.assertEqual(G.open_risk_cap({**GRID, "symbols": []}), GRID["stop_global_pct"] * 1.5 + 0.01)
        self.assertIsNone(G.grid_error({"max_open_risk_pct": None}))
        self.assertIsNone(G.grid_error({"max_open_risk_pct": 0.8}))
        self.assertIsNotNone(G.grid_error({"max_open_risk_pct": 0}))
        self.assertIsNotNone(G.grid_error({"max_open_risk_pct": 11}))

    def test_the_opening_mode_defaults_to_all_together_and_is_validated(self):
        self.assertEqual(G.DEFAULT_GRID["open_mode"], "all")
        self.assertIsNone(G.grid_error({"open_mode": "progressive"}))
        self.assertIsNotNone(G.grid_error({"open_mode": "slow"}))

    def cycle(self, side="BUY", entries=None, **kw):
        c = G.new_cycle(side, 6.0, 0.2, 10000.0, 4000.0, at(2, 3))
        if entries:
            c["entries"] = entries
        return {**c, **kw}

    def decide(self, cycle, **kw):
        options = dict(bid=4000.0, ask=4000.3, per_unit=100.0, equity=10000.0, allow_new=True, hold_ok=True, halted=False)
        options.update(kw)
        return G.decide(cycle, GRID, **options)

    def test_a_position_is_added_one_step_against_the_last_entry_and_never_beyond_the_maximum(self):
        c = self.cycle()
        self.assertEqual(self.decide(c, bid=3995.0, ask=3995.3)["adds"], [])       # 5 below: not yet a step of 6
        self.assertEqual(self.decide(c, bid=3993.6, ask=3993.9)["adds"], [(3994.0, 0.2)])
        self.assertEqual(len(self.decide(c, bid=3975.0, ask=3975.3)["adds"]), 4)   # a big move adds several, up to 5 in all
        self.assertEqual(self.decide(c, bid=3993.0, ask=3993.3, allow_new=False)["adds"], [])  # window closed: nothing new
        self.assertEqual(self.decide(c, bid=3993.0, ask=3993.3, halted=True)["adds"], [])
        self.assertEqual(self.decide(c, bid=3993.0, ask=3993.3, max_adds=1)["adds"], [(3994.0, 0.2)])
        sell = self.cycle("SELL")
        self.assertEqual(self.decide(sell, bid=4006.2, ask=4006.5)["adds"], [(4006.0, 0.2)])  # a SELL adds higher, on the bid

    def test_the_cycle_closes_at_gain_only_with_enough_positions_and_the_minimum_gain(self):
        full = [(4000.0, 0.2), (3994.0, 0.2), (3988.0, 0.2), (3982.0, 0.2), (3976.0, 0.2)]
        low, high = dict(bid=3980.0, ask=3980.3), dict(bid=3990.0, ask=3990.3)
        self.assertIsNone(self.decide(self.cycle(entries=full), **low)["close"])  # the five are open but still losing
        done = self.decide(self.cycle(entries=full), **high)
        self.assertEqual((done["close"], round(done["total"], 2)), ("objectif du cycle", 200.0))
        # only two open: not closed (the rule asks for the full grid), unless the setting is lowered to 1
        two = [(4000.0, 0.2), (3994.0, 0.2)]
        rising = dict(bid=4003.0, ask=4003.3)
        self.assertIsNone(self.decide(self.cycle(entries=two), **rising)["close"])
        self.assertEqual(G.decide(self.cycle(entries=two), {**GRID, "close_min_positions": 1}, bid=4003.0, ask=4003.3, per_unit=100.0,
                                  equity=10000.0, allow_new=True, hold_ok=True, halted=False)["close"], "objectif du cycle")
        # a gain below the minimum (0.1 % of 10 000 = 10) does not close it
        tiny = dict(bid=4000.0 + 0.0, ask=4000.3)
        one = {**self.cycle(entries=[(3999.95, 0.2)]), "step": 6.0}
        self.assertIsNone(G.decide(one, {**GRID, "close_min_positions": 1}, bid=4000.0, ask=4000.3, per_unit=100.0, equity=10000.0,
                                   allow_new=True, hold_ok=True, halted=False)["close"])  # +1 $ only

    def test_the_global_stop_the_end_of_the_session_and_announcements_close_everything(self):
        c = self.cycle(entries=[(4000.0, 0.2), (3994.0, 0.2)])
        crash = self.decide(c, bid=3900.0, ask=3900.3)
        self.assertEqual((crash["close"], crash["total"]), ("stop global", -1500.0))
        wick = self.decide(c, bid=3995.0, ask=3995.3, low_bid=3900.0, low_ask=3900.3)  # the stop is read at the worst price of the bar
        self.assertEqual(wick["close"], "stop global")
        self.assertEqual(self.decide(c, bid=3995.0, ask=3995.3, hold_ok=False)["close"], "fin de session")
        self.assertEqual(self.decide(c, bid=3995.0, ask=3995.3, halted=True)["close"], "annonce américaine")

    def test_the_day_record_stops_the_grid_on_the_target_or_the_loss(self):
        day = G.day_state(None, "2026-12-02", 10000.0)
        self.assertIs(G.day_state(day, "2026-12-02", 99.0), day)             # the same Paris date keeps the record
        self.assertEqual(G.day_state(day, "2026-12-03", 9000.0)["equity0"], 9000.0)
        self.assertIsNone(G.day_finished(day, GRID))
        day["realised"] = 50.0
        self.assertEqual(G.day_finished(day, GRID), "objectif du jour")
        day["realised"] = -4000.0
        self.assertEqual(GRID["max_day_loss_pct"], 0.05)                      # the default: the grid stops for the day at -5 %
        self.assertEqual(G.day_finished(day, GRID), "perte du jour")
        wide = {**GRID, "max_day_loss_pct": 0.5}                              # the operator can still allow more
        self.assertIsNone(G.day_finished(day, wide))                          # 50 % loss allowed: -40 % is fine
        self.assertEqual(G.day_finished(day, wide, floating_now=-1000.0), "perte du jour")
        self.assertEqual(G.day_finished({**day, "realised": -400.0}, GRID), None)            # -4 % is inside the 5 %
        self.assertEqual(G.day_finished({**day, "realised": -400.0}, GRID, floating_now=-150.0), "perte du jour")   # floating counts
        self.assertIsNone(G.day_finished({**day, "realised": 1e6}, {**GRID, "day_target_pct": None, "day_target_usd": None}))


class SettingsTests(unittest.TestCase):
    def test_a_saved_day_loss_of_50_percent_that_was_never_edited_moves_to_5_percent_once(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            store.state_set("autopilot_config", json.dumps({"grid": {"max_day_loss_pct": 0.5, "positions": 6}}))   # what the old pages saved
            config = autopilot.get_config(store)
            self.assertEqual((config["grid"]["max_day_loss_pct"], config["grid"]["positions"]), (0.05, 6))
            self.assertEqual(json.loads(store.state_get("autopilot_config"))["grid"]["max_day_loss_pct"], 0.05)   # saved, not only shown
            self.assertIn("autopilot.config_migrated", [e["kind"] for e in store.journal.events(20)])
            autopilot.set_config(store, {"grid": {"max_day_loss_pct": 0.5}}, author="t")          # a later, deliberate 50 % is respected
            self.assertEqual(autopilot.get_config(store)["grid"]["max_day_loss_pct"], 0.5)
            self.assertEqual(autopilot.get_config(store)["grid"]["max_day_loss_pct"], 0.5)
            autopilot.set_config(store, {"grid": {"max_day_loss_pct": 0.2}}, author="t")
            self.assertEqual(autopilot.get_config(store)["grid"]["max_day_loss_pct"], 0.2)         # any other value is left alone

    def test_the_real_lot_from_the_capital_table_is_a_choice_and_a_fixed_lot_is_the_default(self):
        self.assertFalse(GRID["real_lot_from_capital"])
        self.assertFalse(G.real_lot_ready(G.for_symbol(GRID, "XAUUSD")))                  # no fixed lot: no real cycle
        self.assertTrue(G.real_lot_ready(G.for_symbol({**GRID, "fixed_lot": 0.05}, "XAUUSD")))
        own = {**GRID, "per_symbol": {"XAUUSD": {"fixed_lot": 0.03}}}
        self.assertTrue(G.real_lot_ready(G.for_symbol(own, "XAUUSD")))
        self.assertFalse(G.real_lot_ready(G.for_symbol(own, "Boom 500 Index")))            # a fixed lot is per instrument
        self.assertTrue(G.real_lot_ready(G.for_symbol({**GRID, "real_lot_from_capital": True}, "XAUUSD")))
        self.assertIsNone(G.grid_error({"real_lot_from_capital": True}))
        self.assertIsNotNone(G.grid_error({"real_lot_from_capital": "yes"}))

    def test_the_settings_are_validated_and_kept_apart(self):
        self.assertIsNone(G.grid_error({}))
        self.assertIsNone(G.grid_error({"positions": 5, "close_min_positions": 3, "min_gain_pct": None, "day_target_usd": 1000}))
        for bad in ({"positions": 1}, {"positions": 11}, {"step_atr": 0.1}, {"max_day_loss_pct": 2}, {"stop_global_pct": 0},
                    {"window_start": "9:00"}, {"hard_close": "25:00"}, {"days": [7]}, {"days": [1, 1]}, {"enabled": "yes"},
                    {"sim_steps": [1, 2, 3, 4]}, {"unknown": 1}, {"lot_multiplier": 0}, {"fixed_lot": 0}, {"value_per_unit": {"X": 0}},
                    {"analysis_min_gap_minutes": 0}, {"symbols": ["a"] * 13}, {"close_min_positions": 11}):
            self.assertIsNotNone(G.grid_error(bad), bad)
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            config = autopilot.get_config(store)
            self.assertFalse(config["grid"]["enabled"])                       # real orders are off until the operator switches them on
            self.assertTrue(config["grid"]["simulate"])
            self.assertEqual((config["grid"]["positions"], config["grid"]["max_day_loss_pct"]), (5, 0.05))
            changed = autopilot.set_config(store, {"grid": {"positions": 4, "close_min_positions": 4}}, author="t")["grid"]
            self.assertEqual((changed["positions"], changed["step_atr"]), (4, 1.5))   # a patch keeps what it does not name
            with self.assertRaises(ValueError):
                autopilot.set_config(store, {"grid": {"positions": 3}}, author="t")  # close_min_positions (4) would exceed it
            with self.assertRaises(ValueError):
                autopilot.set_config(store, {"grid": {"stop_global_pct": 5}}, author="t")
            # the other methods' settings are untouched by the grid's
            self.assertNotIn("basket", autopilot.get_config(store))             # the basket mode no longer exists


class Calm:
    """A calendar with no announcement."""
    def halt_reason(self, when, strict=False):
        return None

    def upcoming(self, when, limit):
        return []


def m1_bars(symbol, start, closes, spread=0.3):
    bars = []
    for i, close in enumerate(closes):
        closed = start + timedelta(minutes=i + 1)
        bars.append(base.candle(symbol, closed, close, high=close + 0.2, low=close - 0.2, spread=spread))
    return bars


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = {"now": at(2, 3, 0)}
        self.slow = base.rising("XAUUSD", end=at(2, 3, 0), n=120)
        self.store, self.pilot, _ = base.build(self.folder.name, {"XAUUSD": self.slow}, base.FakeProvider(), calendar=lambda: Calm(),
                                               clock=lambda: self.clock["now"])
        self.value = autopilot.atr(self.slow) if hasattr(autopilot, "atr") else None
        self.engine = self.pilot.grid_engine()
        self.m1 = []
        self.pilot.fetch = lambda symbol, timeframe, count: ((self.m1 if timeframe == "M1" else self.slow)[-count:], {})
        autopilot.set_config(self.store, {"grid": {"positions": 2, "close_min_positions": 2, "fixed_lot": 0.1, "step_atr": 2.0,
                                                    "sim_steps": [], "sim_coin": False, "day_target_pct": None, "open_mode": "progressive"}, "model_variants": ["forced"]}, author="t")

    def run_path(self, closes, start=at(2, 3, 0)):
        """Feed the simulation one minute at a time, like the live loop would see it."""
        grid = G.DEFAULT_GRID | autopilot.get_config(self.store)["grid"]
        for n in range(1, len(closes) + 1):
            self.m1 = m1_bars("XAUUSD", start, closes[:n])
            self.clock["now"] = self.m1[-1].closed_at + timedelta(seconds=10)
            self.engine._last_sim.clear()
            self.engine._sims("XAUUSD", autopilot.get_config(self.store), grid, self.clock["now"])

    def cycles(self):
        return self.store.grid_cycles(kind="sim")

    def test_a_cycle_adds_a_position_one_step_down_then_closes_at_gain_and_the_next_one_starts_at_once(self):
        step = 2.0 * autopilot.atr(self.slow)
        path = [4000.0] * 3 + [4000.0 - step * 1.2] * 2 + [4000.0 - step * 0.2] * 2 + [4000.0 + 3.0] * 2 + [4000.0] * 3
        self.run_path(path)
        rows = self.cycles()
        self.assertGreaterEqual(len(rows), 1)
        first = rows[0]
        self.assertEqual((first["variant"], first["side"], first["positions"], first["reason"]), ("x2", "BUY", 2, "objectif du cycle"))
        self.assertGreater(first["pnl"], 10.0)                              # at least the minimum gain (0.1 % of the capital)
        self.assertAlmostEqual(first["step"], step, places=4)
        self.assertEqual(first["lot"], 0.1)
        # a second cycle began right after the first closed (a direction newer than the first one's was asked for)
        self.assertGreaterEqual(len(self.store.grid_cycles(kind="sim")) + (1 if grid_status(self.store, autopilot.get_config(self.store))
                                                                         ["sim"]["XAUUSD"]["x2"]["open"] else 0), 2)

    def test_in_the_all_together_mode_every_position_of_the_cycle_starts_at_once_and_closes_as_a_whole(self):
        autopilot.set_config(self.store, {"grid": {"open_mode": "all"}}, author="t")
        self.run_path([4000.0] * 3 + [4003.0] * 2)
        rows = self.cycles()
        self.assertEqual((rows[0]["positions"], rows[0]["reason"], rows[0]["side"]), (2, "objectif du cycle", "BUY"))   # both were there from the start
        self.assertGreater(rows[0]["pnl"], 10.0)
        started = [json.loads(self.store.state_get(f"grid:sim:XAUUSD:x2"))]
        self.assertTrue(all(len(c["cycle"]["entries"]) == 2 for c in started if c["cycle"]))

    def test_a_crash_ends_the_cycle_on_the_global_stop(self):
        self.run_path([4000.0] * 3 + [3700.0] * 3)
        rows = self.cycles()
        self.assertEqual(rows[0]["reason"], "stop global")
        self.assertAlmostEqual(rows[0]["pnl"], -1500.0)                     # 15 % of the 10 000 assumed capital
        day = json.loads(self.store.state_get("grid:sim:XAUUSD:x2"))["day"]
        self.assertAlmostEqual(day["realised"], -1500.0)

    def test_nothing_starts_outside_the_window_or_on_an_announcement(self):
        self.run_path([4000.0] * 6, start=at(2, 9, 0))                      # 10:00 Paris: the window is over
        self.assertIsNone(self.store.state_get("grid:sim:XAUUSD:x2") and json.loads(self.store.state_get("grid:sim:XAUUSD:x2"))["cycle"])
        self.engine._halted = lambda when, grid, symbol, strict: "announcement"
        self.run_path([4000.0] * 6, start=at(2, 3, 0))
        self.assertIsNone(json.loads(self.store.state_get("grid:sim:XAUUSD:x2"))["cycle"])

    def test_the_target_of_the_day_stops_the_next_cycle_only_when_the_simulation_is_asked_to_follow_the_day_limits(self):
        autopilot.set_config(self.store, {"grid": {"day_target_usd": 5, "sim_day_limits": True}}, author="t")
        step = 2.0 * autopilot.atr(self.slow)
        self.run_path([4000.0] * 3 + [4000.0 - step * 1.2] * 2 + [4000.0 + 3.0] * 3 + [4000.0] * 8)
        self.assertEqual(len(self.cycles()), 1)                             # one cycle reached the target; none after it
        self.assertEqual(json.loads(self.store.state_get("grid:sim:XAUUSD:x2"))["day"]["done"], "objectif du jour")

    def test_a_simulation_is_a_measurement_so_no_day_target_and_no_day_loss_stops_it_by_default(self):
        self.assertFalse(G.DEFAULT_GRID["sim_day_limits"])
        autopilot.set_config(self.store, {"grid": {"day_target_usd": 5, "max_day_loss_pct": 0.01}}, author="t")   # tight limits, as the real grid may have
        step = 2.0 * autopilot.atr(self.slow)
        self.run_path([4000.0] * 3 + [4000.0 - step * 1.2] * 2 + [4000.0 + 3.0] * 3 + [4000.0] * 8)
        self.assertEqual(len(self.cycles()), 1)                             # the first cycle passed the 5 $ target of the day ...
        state = json.loads(self.store.state_get("grid:sim:XAUUSD:x2"))
        self.assertIsNone(state["day"]["done"])                             # ... which did not stop the day,
        self.assertIsNotNone(state["cycle"])                                # and the next cycle opened at once
        # the real grid keeps its own limits: the same settings still stop a real day
        real = G.day_state(None, "2026-12-02", 10000.0)
        real["realised"] = -150.0
        self.assertEqual(G.day_finished(real, {**G.DEFAULT_GRID, "max_day_loss_pct": 0.01}), "perte du jour")
        self.assertEqual(GridEngine._sim_view({**G.DEFAULT_GRID, "max_day_loss_pct": 0.01, "day_target_usd": 5})["max_day_loss_pct"], 1.0)
        self.assertEqual(GridEngine._sim_view({**G.DEFAULT_GRID, "max_day_loss_pct": 0.01, "sim_day_limits": True})["max_day_loss_pct"], 0.01)

    def test_the_coin_control_and_the_other_steps_run_beside_the_main_grid(self):
        autopilot.set_config(self.store, {"grid": {"sim_steps": [1.0], "sim_coin": True}}, author="t")
        self.assertEqual([v[0] for v in GridEngine.variants(autopilot.get_config(self.store)["grid"] | {})], ["x2", "x1", "coin"])
        self.run_path([4000.0] * 4)
        state = grid_status(self.store, autopilot.get_config(self.store))["sim"]["XAUUSD"]
        self.assertEqual(set(state), {"x2", "x1", "coin"})
        self.assertTrue(all(v["open"] for v in state.values()))             # all three started a cycle

    def test_the_director_is_asked_on_demand_with_a_minimum_gap_and_an_hourly_cap(self):
        calls = lambda: sum(1 for c in self.pilot.model_setup.provider.calls if c[0] == "graph")
        self.run_path([4000.0] * 2)
        self.assertEqual(calls(), 1)                                         # one analysis served the grid that was waiting
        grid = G.DEFAULT_GRID | autopilot.get_config(self.store)["grid"]
        config = autopilot.get_config(self.store)
        last = datetime.fromisoformat(json.loads(self.store.state_get("grid:analyses:XAUUSD"))[-1])
        self.assertIsNone(self.engine._ask_director("XAUUSD", config, grid, last + timedelta(seconds=20)))
        self.assertEqual(calls(), 1)                                         # less than a minute since the last one: refused
        self.assertIsNotNone(self.engine._ask_director("XAUUSD", config, grid, last + timedelta(minutes=2)))
        self.assertEqual(calls(), 2)
        capped = {**grid, "max_analyses_per_hour": 2}
        self.assertIsNone(self.engine._ask_director("XAUUSD", config, capped, last + timedelta(minutes=5)))


class FakeBroker:
    """Stands in for the Executor: a terminal with one instrument, positions that really move with the quote."""
    def __init__(self, store):
        self.store, self.bid, self.ask, self.positions, self.next = store, 4000.0, 4000.3, [], 100
        self.vpu = 100.0
        self.sent, self.moves, self.closed, self.refuse = [], [], [], False
        self.refuse_after = None
        self.quote_moved = 0  # the next N sends are refused because "the quote moved"
        self.targets, self.target_status, self.close_reason = [], "set", "programme"  # broker-side targets: what was asked, how the broker answers

    def grid_view(self, symbol, offset_hours=0.0):
        rows = []
        for p in [p for p in self.positions if p.get("symbol", symbol) == symbol]:
            gain = p["volume"] * self.vpu * ((self.bid - p["price_open"]) if p["side"] == "BUY" else (p["price_open"] - self.ask))
            rows.append({**p, "price_current": self.bid, "profit": round(gain, 2)})
        return {"bid": self.bid, "ask": self.ask, "vpu": self.vpu, "equity": 10000.0, "digits": 2, "volume_min": 0.01, "volume_step": 0.01,
                "volume_max": 100.0, "positions": rows}

    def send(self, store, **kw):
        self.sent.append(kw)
        if self.quote_moved > 0:
            self.quote_moved -= 1
            return {"state": "refused", "code": "broker", "message": "Order not sent: RuntimeError: Broker quote moved; risk must be recalculated"}
        if self.refuse or (self.refuse_after is not None and len(self.positions) >= self.refuse_after):
            return {"state": "refused", "code": "risk", "message": "x"}
        buy = kw["side"] == "BUY"
        price, ticket = (self.ask if buy else self.bid), self.next
        self.next += 1
        lot = kw["basket"]["member_lot"]
        self.positions.append({"ticket": ticket, "side": kw["side"], "volume": lot, "price_open": price, "sl": 0.0, "tp": 1.0,
                               "time": len(self.positions) + ticket, "symbol": kw["symbol"]})
        stop = price - kw["plan"]["stop_distance"] if buy else price + kw["plan"]["stop_distance"]
        store.record_order(decision_id=kw["decision_id"], symbol=kw["symbol"], arm=kw["arm"], side=kw["side"], volume=lot, ticket=ticket,
                           position_ticket=ticket, state="open", entry=price, stop_loss=stop, take_profit=price * 2, opened_at=kw["now"],
                           max_age_seconds=kw["plan"]["max_age_seconds"], basket_id=kw["basket"]["id"])
        return {"state": "open", "ticket": ticket, "volume": lot}

    def move_stops(self, store, moves):
        self.moves.append(moves)
        return [{"ticket": m["ticket"], "status": "moved"} for m in moves]

    def set_targets(self, store, moves):
        self.targets.append(moves)
        out = []
        for m in moves:
            if self.target_status == "set":
                for p in self.positions:
                    if p["ticket"] == m["ticket"]:
                        p["tp"] = m["new_tp"]
            out.append({"ticket": m["ticket"], "status": self.target_status})
        return out

    def close_tickets(self, store, tickets, *, reason):
        self.closed.append((list(tickets), reason))
        self.profit = {p["ticket"]: p["profit"] for p in self.grid_view("XAUUSD")["positions"]}
        self.positions = [p for p in self.positions if p["ticket"] not in tickets]
        return {"status": "sent", "sent": len(tickets), "failed": 0, "not_open": 0}

    def reconcile(self, store, *, now, offset_hours=0.0):
        live = {p["ticket"] for p in self.positions}
        for row in store.open_orders():
            if row["position_ticket"] not in live:
                store.close_order(row["decision_id"], state="closed", profit=self.profit.get(row["position_ticket"], 0.0), reason=self.close_reason, now=now)
        return {}

    def reprice(self, bid):
        self.bid, self.ask = bid, bid + 0.3


class RealGridTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = {"now": at(2, 3, 0)}
        self.slow = base.rising("XAUUSD", end=at(2, 3, 0), n=120)
        self.store, self.pilot, _ = base.build(self.folder.name, {"XAUUSD": self.slow}, base.FakeProvider(), calendar=lambda: Calm(),
                                               clock=lambda: self.clock["now"])
        self.broker = FakeBroker(self.store)
        self.pilot.executor = self.broker
        self.pilot.fetch = lambda symbol, timeframe, count: (self.slow[-count:], {})
        self.step = 2.0 * autopilot.atr(self.slow)
        autopilot.set_config(self.store, {"model_variants": ["forced"], "grid": {
            "enabled": True, "simulate": False, "positions": 2, "close_min_positions": 2, "fixed_lot": 0.1, "step_atr": 2.0,
            "min_gain_pct": None, "min_gain_usd": 10, "day_target_pct": None, "day_target_usd": None, "open_mode": "progressive"}}, author="t")
        self.store.release_killed(author="t", reason="test")
        autopilot.set_mode(self.store, "demo_auto", author="t", execution_available=True)
        self.engine = self.pilot.grid_engine()

    def tick(self, seconds=10):
        self.clock["now"] += timedelta(seconds=seconds)
        self.engine.tick()

    def state(self):
        raw = self.store.state_get("grid:real:XAUUSD")
        return json.loads(raw) if raw else None

    def test_a_cycle_starts_adds_closes_and_the_next_one_follows_with_a_fresh_analysis(self):
        self.tick()
        state = self.state()
        self.assertEqual((state["side"], state["sent"], state["lot"]), ("BUY", 1, 0.1))
        self.assertAlmostEqual(state["step"], self.step, places=4)
        self.assertEqual(self.broker.sent[0]["basket"]["member_lot"], 0.1)
        self.assertEqual(self.broker.sent[0]["arm"], "grid:director")
        meta = json.loads(self.store.state_get(f"basket:{state['id']}"))
        self.assertTrue(meta["grid"])
        # the common emergency stop is brought to the broker for the position that is open
        self.assertEqual(len(self.broker.moves[-1]), 1)
        # the cycle's own limits replace the general ones for these orders only
        limits = self.broker.sent[0]["limits"]
        self.assertEqual(limits.max_daily_loss, 0.05)
        self.assertAlmostEqual(limits.max_open_risk, 0.235)                  # the grids' own cap (15 % x 1.5 + 1 %), not the single orders' 3.5 %
        self.assertEqual(Limits().max_daily_loss, 0.02)
        self.tick()                                                          # the price has not moved: nothing happens
        self.assertEqual(self.state()["sent"], 1)
        self.broker.reprice(4000.0 - self.step * 1.1)                       # one step down: the second position
        self.tick()
        self.assertEqual(self.state()["sent"], 2)
        self.assertEqual(len(self.broker.moves[-1]), 2)                      # both positions get the tighter common stop
        self.tick()
        self.assertEqual(self.state()["sent"], 2)                            # never more than the maximum
        self.broker.reprice(4000.0 - self.step * 1.1 + self.step * 2.5)      # back up: the total is in gain
        self.tick()
        self.assertEqual(self.broker.closed[0][1], "grid objectif du cycle")
        self.assertIsNone(self.state())
        rows = self.store.grid_cycles(kind="real")
        self.assertEqual((rows[0]["reason"], rows[0]["positions"]), ("objectif du cycle", 2))
        self.assertGreater(rows[0]["pnl"], 10)
        # no rest: after a minute a new analysis gives a new direction and the next cycle opens
        self.tick(seconds=70)
        self.assertEqual(self.state()["sent"], 1)
        self.assertEqual(len(self.store.grid_cycles(kind="real")), 1)
        self.assertGreaterEqual(sum(1 for c in self.pilot.model_setup.provider.calls if c[0] == "graph"), 2)

    def test_a_cycle_that_hit_the_broker_stop_is_booked_with_its_loss(self):
        self.tick()
        order = self.store.open_orders()[0]
        self.broker.positions = []                                           # the broker's stop closed it
        self.broker.profit = {order["position_ticket"]: -1500.0}
        self.tick()
        rows = self.store.grid_cycles(kind="real")
        self.assertEqual((rows[0]["reason"], rows[0]["pnl"]), ("stop du courtier", -1500.0))
        day = json.loads(self.store.state_get("grid:day:real:XAUUSD"))
        self.assertEqual((day["realised"], day["cycles"]), (-1500.0, 1))

    def test_the_target_of_the_day_ends_the_grid_for_the_day_and_a_new_day_starts_again(self):
        autopilot.set_config(self.store, {"grid": {"day_target_usd": 15}}, author="t")
        self.tick()
        self.broker.reprice(4000.0 + 2.0)                                    # +$20 on one position: with close_min_positions 2 it waits
        autopilot.set_config(self.store, {"grid": {"close_min_positions": 1}}, author="t")
        self.tick()
        self.assertIsNone(self.state())
        day = json.loads(self.store.state_get("grid:day:real:XAUUSD"))
        self.assertEqual(day["done"], "objectif du jour")
        self.broker.reprice(4000.0)
        self.tick(seconds=120)
        self.assertIsNone(self.state())                                      # done for the day: no new cycle
        self.clock["now"] = at(3, 3, 0)                                      # the next Paris day
        self.tick(seconds=120)
        self.assertIsNotNone(self.state())

    def test_the_day_loss_closes_an_open_cycle_and_stops_the_day(self):
        autopilot.set_config(self.store, {"grid": {"max_day_loss_pct": 0.05, "stop_global_pct": 0.5}}, author="t")
        self.tick()
        self.broker.reprice(4000.0 - 60.0)                                   # -$600 on 10 000: more than 5 %
        self.tick()
        self.assertEqual(self.broker.closed[-1][1], "grid perte du jour")

    def test_nothing_new_starts_when_off_killed_outside_the_window_and_a_single_order_does_not_hold_it_back(self):
        self.store.set_killed()                                              # an emergency stop stops the grid too
        self.tick()
        self.assertIsNone(self.state())
        self.store.release_killed(author="t", reason="test")
        self.engine._put("grid:real:XAUUSD", None)
        autopilot.set_config(self.store, {"grid": {"enabled": False}}, author="t")   # the grid's own switch is off
        self.tick()
        self.assertIsNone(self.state())
        autopilot.set_config(self.store, {"grid": {"enabled": True}}, author="t")
        self.clock["now"] = at(2, 9, 0)                                      # 10:00 Paris
        self.tick()
        self.assertIsNone(self.state())
        self.clock["now"] = at(2, 3, 0)
        self.store.record_order(decision_id="old", symbol="XAUUSD", arm="forced:director", side="BUY", state="open",
                                opened_at=at(2, 2, 0), volume=0.1, position_ticket=9, entry=4000.0, stop_loss=3990.0, take_profit=4020.0)
        self.tick()
        self.assertIsNotNone(self.state())                                   # an open single order does not hold the grid back

    def test_the_grid_has_its_own_switch_and_works_whatever_the_state_of_the_automatic_orders(self):
        for mode in ("observe", "off"):
            autopilot.set_mode(self.store, mode, author="t")                      # the other methods' automatic orders are off ...
            self.assertTrue(self.store.killed())                                  # ... and stopped, for them
            self.assertEqual(self.store.state_get("kill_reason"), "mode_change")
            self.assertFalse(self.store.killed(for_grid=True))                    # but this is not an emergency for the grid
            self.engine._put("grid:real:XAUUSD", None)
            self.tick(seconds=130)                                                # (a minute and more since the last analysis)
            self.assertEqual(self.state()["sent"], 1, mode)                       # the grid opens its first position all the same
            self.broker.positions = []
            self.store.close_order(self.store.open_orders()[0]["decision_id"], state="closed", profit=0.0, reason="x", now=at(2, 3, 0))
        self.engine._put("grid:real:XAUUSD", None)
        self.store.set_killed()                                                   # a real emergency stops the grid as well
        self.assertEqual(self.store.state_get("kill_reason"), "emergency")
        self.assertTrue(self.store.killed(for_grid=True))
        self.tick(seconds=120)
        self.assertIsNone(self.state())
        self.store.release_killed(author="t", reason="test")
        self.assertEqual(self.store.state_get("kill_reason"), "")

    def test_the_end_of_the_window_stops_additions_and_the_hard_close_ends_the_cycle(self):
        self.tick()
        self.clock["now"] = at(2, 8, 5)                                      # 09:05 Paris: past the end of the window
        self.broker.reprice(4000.0 - self.step * 1.5)
        self.tick()
        self.assertEqual(self.state()["sent"], 1)                            # no position added any more
        self.assertEqual(self.broker.closed, [])                             # ... but the open cycle is held
        self.clock["now"] = at(2, 12, 1)                                     # 13:01 Paris: the hard close
        self.tick()
        self.assertEqual(self.broker.closed[-1][1], "grid fin de session")

    def test_an_announcement_closes_the_cycle(self):
        self.tick()
        self.engine._halted = lambda when, grid, symbol, strict: "annonce"
        self.tick()
        self.assertEqual(self.broker.closed[-1][1], "grid annonce américaine")

    def test_a_small_lot_on_a_cheap_instrument_gets_a_stop_and_a_target_the_broker_can_accept(self):
        self.broker.vpu = 1.0                                                # a synthetic index: one dollar per price unit per lot
        autopilot.set_config(self.store, {"grid": {"fixed_lot": 0.1}}, author="t")
        self.tick()
        plan = self.broker.sent[0]["plan"]
        price = self.broker.ask
        self.assertLessEqual(plan["stop_distance"], 0.5 * price)                # the unclamped distance would be 15 450, beyond the price
        self.assertGreater(price - plan["stop_distance"], 0)                    # a BUY stop above zero
        self.assertGreater(price - plan["reward_multiple"] * plan["stop_distance"], 0)   # and a target a SELL could also have
        moves = self.broker.moves[-1]
        self.assertGreaterEqual(moves[0]["new_sl"], 0.5 * price - 1)            # the common emergency stop is clamped the same way

    def test_a_target_is_placed_at_the_broker_once_the_cycle_can_close_and_moves_when_a_position_is_added(self):
        self.tick()
        self.assertEqual(self.broker.targets, [])                            # one position of two: the cycle cannot close yet, no target
        self.broker.reprice(4000.0 - self.step * 1.1)
        self.tick()                                                          # the second position opens: the cycle can close at gain
        self.assertEqual(self.state()["sent"], 2)
        moves = self.broker.targets[-1]
        self.assertEqual(len(moves), 2)
        self.assertEqual(len({m["new_tp"] for m in moves}), 1)               # one common price for every member
        entries = [(p["price_open"], p["volume"]) for p in self.broker.positions]
        target = moves[0]["new_tp"]
        gain = G.floating("BUY", entries, target, target + 0.3, 100.0)
        self.assertGreaterEqual(gain, 10.0 - 1e-6)                           # the broker closes the cycle at the minimum gain, not below
        self.assertLess(gain, 10.0 + 0.2 * 100.0 * 0.01 + 1e-6)
        events = [e for e in self.store.journal.events(60) if e["kind"] == "autopilot.grid_target"]
        self.assertEqual(json.loads(events[0]["payload"])["results"], {"set": 2})
        self.assertTrue(self.state()["tp"]["ok"])
        before = len(self.broker.targets)
        self.tick()
        self.tick()
        self.assertEqual(len(self.broker.targets), before)                   # already in place: nothing is asked again

    def test_a_target_too_close_to_the_quote_is_tried_again_and_said_only_once(self):
        self.broker.target_status = "too_close"
        self.tick()
        self.broker.reprice(4000.0 - self.step * 1.1)
        self.tick()
        self.assertFalse(self.state()["tp"]["ok"])
        asked = len(self.broker.targets)
        self.tick(seconds=1)
        self.assertEqual(len(self.broker.targets), asked)                    # not at every look: a few seconds apart
        self.tick(seconds=5)
        self.assertEqual(len(self.broker.targets), asked + 1)                # tried again
        events = [e for e in self.store.journal.events(80) if e["kind"] == "autopilot.grid_target"]
        self.assertEqual(len(events), 1)                                     # the same refusal is journaled once, not at every look
        self.broker.target_status = "set"
        self.tick(seconds=5)
        self.assertTrue(self.state()["tp"]["ok"])
        self.assertEqual(len([e for e in self.store.journal.events(80) if e["kind"] == "autopilot.grid_target"]), 2)

    def test_when_the_broker_closes_part_of_the_cycle_at_its_target_the_rest_is_closed_at_once(self):
        self.tick()
        self.broker.reprice(4000.0 - self.step * 1.1)
        self.tick()
        self.assertEqual(len(self.broker.positions), 2)
        gone = self.broker.positions.pop(0)                                  # the broker target took one position
        self.broker.profit = {gone["ticket"]: 6.0}
        self.broker.close_reason = "objectif"
        self.tick()
        self.assertEqual(self.broker.closed[-1][1], "grid reste du cycle (objectif du courtier)")
        self.assertEqual(len(self.broker.closed[-1][0]), 1)                  # the one still open
        self.assertIsNone(self.state())
        self.assertEqual(len(self.store.grid_cycles(kind="real")), 1)

    def test_a_cycle_closed_at_the_broker_by_its_target_is_booked_as_a_target(self):
        self.tick()
        self.broker.reprice(4000.0 - self.step * 1.1)
        self.tick()
        orders = self.store.open_orders()
        self.broker.positions = []                                            # both reached the common target
        self.broker.profit = {o["position_ticket"]: 6.0 for o in orders}
        self.broker.close_reason = "objectif"
        self.tick()
        rows = self.store.grid_cycles(kind="real")
        self.assertEqual((rows[0]["reason"], rows[0]["pnl"]), ("objectif du courtier", 12.0))

    def test_the_fast_lane_looks_only_at_open_real_cycles_and_closes_one_that_reached_its_gain(self):
        self.assertFalse(self.engine.has_open_real())
        self.assertEqual(self.engine.follow_open(), 0)
        self.assertEqual(self.broker.sent, [])                               # the lane never opens a cycle
        self.tick()
        self.assertTrue(self.engine.has_open_real())
        self.broker.reprice(4000.0 - self.step * 1.1)
        self.engine.follow_open()                                            # a second position, found by the lane alone
        self.assertEqual(self.state()["sent"], 2)
        self.broker.reprice(4000.0 - self.step * 1.1 + self.step * 2.5)
        self.clock["now"] += timedelta(seconds=2)
        self.assertEqual(self.engine.follow_open(), 1)
        self.assertEqual(self.broker.closed[-1][1], "grid objectif du cycle")
        self.assertIsNone(self.state())

    def test_in_the_all_together_mode_the_cycle_opens_every_position_in_one_pass(self):
        autopilot.set_config(self.store, {"grid": {"open_mode": "all", "positions": 3, "close_min_positions": 3}}, author="t")
        self.tick()
        self.assertEqual(self.state()["sent"], 3)                                 # three positions, no waiting for the price
        self.assertEqual(len(self.broker.sent), 3)
        self.assertEqual(len(self.broker.moves[-1]), 3)                           # all three share the tighter emergency stop
        started = [e for e in self.store.journal.events(30) if e["kind"] == "autopilot.grid_started"]
        self.assertEqual(json.loads(started[0]["payload"])["positions"], 3)
        self.broker.reprice(4000.0 + 2.0)                                         # the total of the three is in gain: one closing, as a whole
        self.tick()
        self.assertEqual(len(self.broker.closed[-1][0]), 3)
        self.assertEqual(self.broker.closed[-1][1], "grid objectif du cycle")
        self.assertIsNone(self.state())
        self.assertEqual(self.store.grid_cycles(kind="real")[0]["positions"], 3)

    def test_a_quote_that_moved_is_retried_so_the_cycle_gets_all_its_positions(self):
        autopilot.set_config(self.store, {"grid": {"open_mode": "all", "positions": 3, "close_min_positions": 3}}, author="t")
        self.broker.quote_moved = 3                                               # a fast index: the quote moves before three of the sends
        self.tick()
        self.assertEqual(self.state()["sent"], 3)                                 # no smaller cycle: each refused position was asked again
        ids = [kw["decision_id"] for kw in self.broker.sent]
        self.assertEqual(len(self.broker.sent), 6)                                # three refusals, three positions
        self.assertEqual(len(set(ids)), len(ids))                                 # every attempt is a decision of its own
        self.assertEqual(len(self.store.open_orders()), 3)

    def test_a_quote_that_keeps_moving_gives_up_after_a_few_tries_and_the_cycle_is_completed_later(self):
        autopilot.set_config(self.store, {"grid": {"open_mode": "all", "positions": 3, "close_min_positions": 3}}, author="t")
        self.broker.quote_moved = 12
        self.tick()
        self.assertIsNone(self.state())                                           # not one position opened: no cycle, a minute of backoff
        self.assertEqual(len(self.broker.sent), 5)                                # the first try and four more, then it stops
        self.broker.quote_moved = 0
        self.tick(seconds=130)
        self.assertEqual(self.state()["sent"], 3)

    def test_a_smaller_cycle_is_completed_at_the_market_in_the_all_together_mode(self):
        autopilot.set_config(self.store, {"grid": {"open_mode": "all", "positions": 3, "close_min_positions": 3}}, author="t")
        self.broker.refuse_after = 1                                              # the broker takes one position, then refuses
        self.tick()
        self.assertEqual(self.state()["sent"], 1)
        self.broker.refuse_after = None
        self.tick(seconds=40)                                                     # a pass later (after the short wait): one more, at the market
        self.assertEqual(self.state()["sent"], 2)
        self.tick(seconds=15)
        self.assertEqual(self.state()["sent"], 3)                                 # the cycle asked for is whole
        self.tick(seconds=15)
        self.assertEqual(self.state()["sent"], 3)                                 # and nothing more

    def test_in_the_all_together_mode_a_refusal_leaves_a_smaller_cycle_that_goes_on(self):
        autopilot.set_config(self.store, {"grid": {"open_mode": "all", "positions": 3, "close_min_positions": 3}}, author="t")
        self.broker.refuse_after = 1                                              # the broker accepts the first position only
        self.tick()
        self.assertEqual(self.state()["sent"], 1)
        self.assertIsNotNone(self.state()["retry_at"])
        self.assertIn("autopilot.grid_refused", [e["kind"] for e in self.store.journal.events(30)])

    def test_the_interface_says_where_the_next_position_of_a_progressive_cycle_opens(self):
        self.tick()
        real = grid_status(self.store, autopilot.get_config(self.store))["real"]["XAUUSD"]
        self.assertEqual((real["sent"], real["max_positions"]), (1, 2))
        self.assertAlmostEqual(real["next_level"], self.broker.ask - self.step, places=3)    # the last entry minus one step
        self.broker.reprice(4000.0 - self.step * 1.1)
        self.tick()
        self.assertNotIn("next_level", grid_status(self.store, autopilot.get_config(self.store))["real"]["XAUUSD"])   # the cycle is complete

    def test_a_refused_first_position_leaves_no_cycle_and_a_refused_addition_is_retried(self):
        self.broker.refuse = True
        self.tick()
        self.assertIsNone(self.state())
        self.assertIn("autopilot.grid_refused", [e["kind"] for e in self.store.journal.events(30)])
        self.tick(seconds=30)                                                # a minute of backoff
        self.assertEqual(len(self.broker.sent), 1)
        self.broker.refuse = False
        self.tick(seconds=120)
        self.assertEqual(self.state()["sent"], 1)
        self.broker.refuse = True
        self.broker.reprice(4000.3 - self.step * 1.2 - 0.3)
        self.tick()
        self.assertEqual(self.state()["sent"], 1)
        self.assertIsNotNone(self.state()["retry_at"])
        self.broker.refuse = False
        self.tick(seconds=40)
        self.assertEqual(self.state()["sent"], 2)

    def test_a_restart_picks_the_open_cycle_up_again(self):
        self.tick()
        self.engine = type(self.engine)(self.pilot)                          # a new process: only the store remains
        self.broker.reprice(4000.0 - self.step * 1.1)
        self.tick()
        self.assertEqual(self.state()["sent"], 2)

    def test_single_orders_keep_working_beside_the_real_grid_unless_the_operator_pauses_them(self):
        plan = {"stop_distance": 1.0, "reward_multiple": 2.0, "horizon_bars": 48}
        summary = {}
        self.pilot._execute_arms("XAUUSD", "c", plan, 300, autopilot.get_config(self.store), summary, at(2, 3))
        self.assertNotEqual(summary.get("orders"), {"all": "grid"})                       # the default: both work the instrument
        self.assertEqual(autopilot.get_config(self.store)["grid"]["single_orders"], "keep")
        autopilot.set_config(self.store, {"grid": {"single_orders": "pause"}}, author="t")
        summary = {}
        self.pilot._execute_arms("XAUUSD", "c", plan, 300, autopilot.get_config(self.store), summary, at(2, 3))
        self.assertEqual(summary["orders"], {"all": "grid"})                              # paused on the operator's choice
        autopilot.set_config(self.store, {"grid": {"enabled": False}}, author="t")        # a stopped grid never pauses anything
        summary = {}
        self.pilot._execute_arms("XAUUSD", "c", plan, 300, autopilot.get_config(self.store), summary, at(2, 3))
        self.assertNotEqual(summary.get("orders"), {"all": "grid"})
        with self.assertRaises(ValueError):
            autopilot.set_config(self.store, {"grid": {"single_orders": "stop"}}, author="t")

    def test_a_real_cycle_needs_a_fixed_lot_and_without_one_the_instrument_is_left_to_the_simulation(self):
        autopilot.set_config(self.store, {"grid": {"fixed_lot": None}}, author="t")
        self.tick()
        self.assertIsNone(self.state())                                              # no fixed lot: nothing opens, nothing is sent
        self.assertEqual(self.broker.sent, [])
        kinds = [e["kind"] for e in self.store.journal.events(40)]
        self.assertEqual(kinds.count("autopilot.grid_lot_required"), 1)
        self.tick(seconds=120)
        self.assertEqual([e["kind"] for e in self.store.journal.events(80)].count("autopilot.grid_lot_required"), 1)   # said once an hour
        self.assertEqual(grid_status(self.store, autopilot.get_config(self.store))["needs_lot"], ["XAUUSD"])
        autopilot.set_config(self.store, {"grid": {"fixed_lot": 0.05}}, author="t")  # the operator gives it a lot: the real grid opens
        self.tick(seconds=130)
        self.assertEqual((self.state()["sent"], self.state()["lot"]), (1, 0.05))
        self.assertEqual(grid_status(self.store, autopilot.get_config(self.store))["needs_lot"], [])

    def test_the_capital_table_can_still_size_real_cycles_when_the_operator_asks_for_it(self):
        autopilot.set_config(self.store, {"grid": {"fixed_lot": None, "real_lot_from_capital": True, "lot_base": 0.07, "lot_per_capital": 0.0,
                                                   "lot_multiplier": 1.0, "lot_max": 5.0}}, author="t")
        self.tick()
        self.assertEqual((self.state()["sent"], self.state()["lot"]), (1, 0.07))

    def test_single_orders_are_paused_only_where_the_real_grid_has_a_lot_to_work_with(self):
        plan = {"stop_distance": 1.0, "reward_multiple": 2.0, "horizon_bars": 48}
        autopilot.set_config(self.store, {"grid": {"single_orders": "pause"}}, author="t")
        summary = {}
        self.pilot._execute_arms("XAUUSD", "c", plan, 300, autopilot.get_config(self.store), summary, at(2, 3))
        self.assertEqual(summary["orders"], {"all": "grid"})                          # a fixed lot: the grid works it alone
        autopilot.set_config(self.store, {"grid": {"fixed_lot": None}}, author="t")
        summary = {}
        self.pilot._execute_arms("XAUUSD", "c", plan, 300, autopilot.get_config(self.store), summary, at(2, 3))
        self.assertNotEqual(summary.get("orders"), {"all": "grid"})                   # no lot: the grid opens nothing here, so the single order goes

    def test_the_interface_status_shows_the_cycle_and_the_day(self):
        self.tick()
        status = grid_status(self.store, autopilot.get_config(self.store))
        self.assertEqual(status["real"]["XAUUSD"]["sent"], 1)
        self.assertIn("XAUUSD", status["day"])
        self.assertTrue(status["enabled"])


class DirectionMarkTests(unittest.TestCase):
    """What each answer of the director was worth: the price it was given at, then 5, 15 and 60 minutes later. Measure only."""

    def setUp(self):
        from trading_pro.market import Candle
        self.Candle = Candle
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = {"now": at(2, 3, 0, 20)}
        self.slow = base.rising("XAUUSD", end=at(2, 3, 0), n=120)
        self.store, self.pilot, _ = base.build(self.folder.name, {"XAUUSD": self.slow}, base.FakeProvider(), calendar=lambda: Calm(),
                                               clock=lambda: self.clock["now"])
        self.pilot.executor = FakeBroker(self.store)
        self.gap = set()                                   # one-minute bars that never arrive (closed market, hole in the data)
        self.price = lambda minute: 2000.0 + 0.1 * minute  # mid price at each minute of the day, minutes since 03:00 Paris-less test clock
        self.pilot.fetch = self.fetch
        autopilot.set_config(self.store, {"model_variants": ["forced"], "grid": {"enabled": False, "simulate": False, "fixed_lot": 0.1}}, author="t")
        self.engine = self.pilot.grid_engine()

    def bar(self, closed):
        minutes = int((closed - at(2, 3, 0)).total_seconds() // 60)
        mid = self.price(minutes)
        return self.Candle("XAUUSD", closed - timedelta(minutes=1), closed, mid, mid, mid, mid, mid - 0.1, mid + 0.1, "T")

    def fetch(self, symbol, timeframe, count):
        if timeframe != "M1":
            return self.slow[-count:], {}
        now = self.clock["now"]
        out, t = [], at(2, 3, 0) - timedelta(minutes=30)
        while t <= now:
            if t not in self.gap:
                out.append(self.bar(t))
            t += timedelta(minutes=1)
        return out[-count:], {}

    def ask(self):
        config = autopilot.get_config(self.store)
        from trading_pro.autopilot_grid import grid_config
        return self.engine._ask_director("XAUUSD", config, grid_config(config), self.clock["now"])

    def test_an_answer_is_noted_with_the_price_it_was_given_at_and_the_later_prices_are_filled_in(self):
        entry = self.ask()
        self.assertEqual(entry["action"], "BUY")
        mark = self.store.direction_marks("XAUUSD")[0]
        self.assertEqual((mark["action"], mark["done"]), ("BUY", 0))
        self.assertEqual(json.loads(mark["votes"]), entry["votes"])
        self.assertEqual(mark["entry_bar"], at(2, 3, 0).isoformat())                 # the last closed one-minute bar
        self.assertAlmostEqual(mark["entry_mid"], 2000.0)
        self.assertAlmostEqual(mark["entry_spread"], 0.2)
        self.assertEqual(self.engine.resolve_marks(["XAUUSD"]), 0)                    # nothing is due yet
        for minutes, field in ((5, "mid5"), (15, "mid15"), (60, "mid60")):
            self.clock["now"] = at(2, 3, 0) + timedelta(minutes=minutes, seconds=20)
            self.engine._last_mark_pass.clear()
            self.engine.resolve_marks(["XAUUSD"])
            self.assertAlmostEqual(self.store.direction_marks("XAUUSD")[0][field], 2000.0 + 0.1 * minutes)   # the bar closing that long after
        self.assertEqual(self.store.direction_marks("XAUUSD")[0]["done"], 1)
        self.assertEqual(self.store.pending_direction_marks("XAUUSD"), [])

    def test_a_missing_bar_leaves_the_price_empty_and_the_mark_is_closed_after_70_minutes(self):
        self.ask()
        self.gap = {at(2, 3, 15) + timedelta(minutes=k) for k in range(0, 4)}          # no bar from 15 to 18 minutes after
        self.clock["now"] = at(2, 3, 0) + timedelta(minutes=61)
        self.engine.resolve_marks(["XAUUSD"])
        mark = self.store.direction_marks("XAUUSD")[0]
        self.assertIsNone(mark["mid15"])
        self.assertAlmostEqual(mark["mid5"], 2000.5)
        self.assertEqual(mark["done"], 0)                                              # still waiting: the bar could come late
        self.clock["now"] = at(2, 3, 0) + timedelta(minutes=71)
        self.engine._last_mark_pass.clear()
        self.engine.resolve_marks(["XAUUSD"])
        mark = self.store.direction_marks("XAUUSD")[0]
        self.assertEqual((mark["done"], mark["mid15"]), (1, None))

    def test_nothing_is_noted_without_a_recent_price_and_a_failed_analysis_is_not_a_mark(self):
        self.pilot.fetch = lambda symbol, timeframe, count: ([self.bar(at(2, 2, 0))], {}) if timeframe == "M1" else (self.slow[-count:], {})
        self.ask()
        self.assertEqual(self.store.direction_marks("XAUUSD"), [])                     # the last bar is an hour old: the market is closed
        self.pilot.fetch = self.fetch
        self.clock["now"] += timedelta(minutes=5)
        self.pilot.model_setup = None                                                  # no analysis can be made
        self.ask()
        self.assertEqual(self.store.direction_marks("XAUUSD"), [])

    def test_the_summary_gives_the_move_in_the_direction_answered_for_each_horizon(self):
        for minute, action, rising in ((0, "BUY", True), (1, "SELL", True), (2, "WAIT", True)):
            self.store.record_direction_mark(mark_id=f"m{minute}", symbol="XAUUSD", at=at(2, 3, minute).isoformat(), action=action, votes={},
                                             entry_bar=at(2, 3, minute).isoformat(), entry_mid=2000.0, entry_spread=0.2)
            self.store.update_direction_mark(f"m{minute}", mid5=2001.0, mid15=1999.0, done=1)
        from trading_pro.autopilot_grid import direction_summary
        summary = direction_summary(self.store, "XAUUSD")
        self.assertEqual(summary["BUY"]["horizons"]["5"], {"n": 1, "mean_move": 1.0, "right": 1.0})
        self.assertEqual(summary["BUY"]["horizons"]["15"], {"n": 1, "mean_move": -1.0, "right": 0.0})
        self.assertEqual(summary["SELL"]["horizons"]["5"], {"n": 1, "mean_move": -1.0, "right": 0.0})   # a SELL gains when the price falls
        self.assertEqual(summary["SELL"]["horizons"]["15"]["mean_move"], 1.0)
        self.assertEqual(summary["WAIT"]["horizons"]["5"], {"n": 1, "mean_move": 1.0, "right": None})   # no side to be right about
        self.assertEqual(summary["BUY"]["horizons"]["60"], {"n": 0, "mean_move": None, "right": None})
        self.assertAlmostEqual(summary["BUY"]["mean_spread"], 0.2)

    def test_the_grid_pass_fills_the_marks_and_the_status_shows_the_summary(self):
        autopilot.set_config(self.store, {"grid": {"symbols": ["XAUUSD"]}}, author="t")
        self.ask()
        self.clock["now"] = at(2, 3, 0) + timedelta(minutes=6)
        self.engine.tick()                                                              # the normal pass resolves what is due
        self.assertAlmostEqual(self.store.direction_marks("XAUUSD")[0]["mid5"], 2000.5)
        status = grid_status(self.store, autopilot.get_config(self.store))
        self.assertEqual(status["direction"]["XAUUSD"]["BUY"]["n"], 1)


class StatsAndViewTests(unittest.TestCase):
    def test_cycles_are_summarised_per_version_and_shown_in_the_report_and_the_positions_view(self):
        from trading_pro import autopilot_stats, weekly_report
        from trading_pro.service import Service
        with tempfile.TemporaryDirectory() as temp:
            service = Service(f"{temp}/t.db")
            store = service.store
            rows = [("real", "real", 20.0, "objectif du cycle"), ("real", "real", -50.0, "stop global"),
                    ("sim", "x1.5", 12.0, "objectif du cycle"), ("sim", "coin", -3.0, "fin de session")]
            for i, (kind, variant, pnl, reason) in enumerate(rows):
                store.record_grid_cycle(cycle_id=f"c{i}", kind=kind, variant=variant, symbol="XAUUSD", started_at="2026-11-29T04:00:00+00:00",
                                        ended_at="2026-11-29T05:00:00+00:00", side="BUY", positions=5, step=1.0, lot=0.1, equity0=10000,
                                        pnl=pnl, reason=reason)
            groups = autopilot_stats.grid_performance(store)["groups"]
            self.assertEqual((groups["real"]["cycles"], groups["real"]["wins"], groups["real"]["pnl"], groups["real"]["worst"]), (2, 1, -30.0, -50.0))
            self.assertEqual(groups["real"]["reasons"], {"objectif du cycle": 1, "stop global": 1})
            self.assertTrue(groups["real"]["small_sample"])
            self.assertEqual(set(groups), {"real", "x1.5", "coin"})
            self.assertEqual(autopilot_stats.grid_performance(store, since="2026-12-01T00:00:00+00:00")["groups"], {})
            report = weekly_report.build_report(store, days=7, now=datetime(2026, 11, 30, tzinfo=UTC))
            self.assertIn("## Grille (cycles enchaînés)", report["markdown"])
            self.assertIn("| réelle | 2 | 1 |", report["markdown"])
            self.assertIn("simulée x1.5", report["markdown"])
            # a real grid is shown as ONE line in the positions, marked as a grid
            store.record_order(decision_id="m1", symbol="XAUUSD", arm="grid:director", side="BUY", state="open", opened_at=at(2, 3), volume=0.1,
                               position_ticket=1, entry=4000.0, stop_loss=3900.0, take_profit=5000.0, basket_id="G1")
            store.record_order(decision_id="m2", symbol="XAUUSD", arm="grid:director", side="BUY", state="open", opened_at=at(2, 3), volume=0.1,
                               position_ticket=2, entry=3994.0, stop_loss=3900.0, take_profit=5000.0, basket_id="G1")
            store.state_set("basket:G1", json.dumps({"symbol": "XAUUSD", "grid": True}))
            view = service.positions_view()["positions"]
            self.assertEqual(len(view), 1)
            self.assertEqual((view[0]["basket"]["members"], view[0]["basket"]["grid"], round(view[0]["volume"], 2)), (2, True, 0.2))
            self.assertEqual(service.read("/autopilot/performance", {})["grid"]["groups"]["real"]["cycles"], 2)


class PerInstrumentTests(unittest.TestCase):
    def test_an_instrument_can_have_its_own_lot_step_positions_and_window(self):
        grid = {**G.DEFAULT_GRID, "per_symbol": {"Volatility 10 Index": {"fixed_lot": 5.0, "step_atr": 2.5, "positions": 3,
                                                                             "window_start": "00:00", "window_end": "23:59",
                                                                             "hard_close": "23:59", "all_days": True}}}
        gold = G.for_symbol(grid, "XAUUSD")
        self.assertEqual((gold["positions"], gold["step_atr"], gold["fixed_lot"], gold["window_end"]), (5, 1.5, None, "09:00"))
        own = G.for_symbol(grid, "Volatility 10 Index")
        self.assertEqual((own["positions"], own["step_atr"], own["fixed_lot"], own["window_end"], own["days"]),
                         (3, 2.5, 5.0, "23:59", list(range(7))))
        self.assertEqual(own["close_min_positions"], 3)                     # never more than the instrument's own maximum
        self.assertNotIn("per_symbol", own)
        saturday_noon = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
        self.assertFalse(G.session(saturday_noon, gold)["allow_new"])       # gold: weekdays, the Asian window
        self.assertTrue(G.session(saturday_noon, own)["allow_new"])         # a synthetic index: any day, all day
        self.assertEqual(G.lot_for(10000, own), 5.0)

    def test_the_instrument_settings_are_validated(self):
        self.assertIsNone(G.grid_error({"per_symbol": {"Boom 500 Index": {"fixed_lot": 1, "all_days": True, "window_start": "00:00"}}}))
        # a synthetic index is traded in lots of tens or hundreds: the broker's own limit decides, not this setting
        self.assertIsNone(G.grid_error({"per_symbol": {"Boom 500 Index": {"fixed_lot": 150}}, "lot_max": 500, "fixed_lot": 250}))
        self.assertIsNotNone(G.grid_error({"per_symbol": {"Boom 500 Index": {"fixed_lot": 200000}}}))
        for bad in ({"X": {"fixed_lot": 0}}, {"X": {"step_atr": 50}}, {"X": {"positions": 1}}, {"X": {"window_end": "9"}},
                    {"X": {"all_days": "yes"}}, {"X": {"unknown": 1}}, {"X": 3}, [1]):
            self.assertIsNotNone(G.grid_error({"per_symbol": bad}), bad)

    def test_another_instrument_is_simulated_with_the_value_per_unit_read_from_the_broker(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        symbol = "Volatility 10 Index"
        slow = base.rising(symbol, end=at(2, 3, 0), n=120)
        clock = {"now": at(2, 3, 0)}
        store, pilot, _ = base.build(folder.name, {symbol: slow}, base.FakeProvider(), calendar=lambda: Calm(), clock=lambda: clock["now"])
        broker = FakeBroker(store)
        pilot.executor = broker
        m1 = []
        pilot.fetch = lambda s, timeframe, count: ((m1 if timeframe == "M1" else slow)[-count:], {})
        autopilot.set_config(store, {"model_variants": ["forced"], "grid": {
            "symbols": [symbol], "positions": 2, "close_min_positions": 2, "sim_steps": [], "sim_coin": False,
            "per_symbol": {symbol: {"fixed_lot": 0.5, "window_start": "00:00", "window_end": "23:59", "hard_close": "23:59", "all_days": True}}}}, author="t")
        engine = pilot.grid_engine()
        m1[:] = m1_bars(symbol, at(2, 3, 0), [100.0] * 3)
        clock["now"] = m1[-1].closed_at + timedelta(seconds=10)
        engine.tick()
        self.assertEqual(json.loads(store.state_get(f"grid:vpu:{symbol}")), 100.0)   # read once from the broker and kept
        state = json.loads(store.state_get(f"grid:sim:{symbol}:x1.5"))
        self.assertEqual(state["cycle"]["lot"], 0.5)                                  # this instrument's own lot, not the gold table


class SwitchTests(unittest.TestCase):
    def call(self, cls, method, path, body=b"", key=None):
        import io
        from email.message import Message
        handler = cls.__new__(cls)
        headers = Message()
        headers["Content-Length"] = str(len(body))
        if key:
            headers["X-Operator-Key"] = key
        handler.wfile, handler.rfile = io.BytesIO(), io.BytesIO(body)
        handler.request_version, handler.requestline = "HTTP/1.1", f"{method} {path} HTTP/1.1"
        handler.command, handler.path, handler.headers = method, path, headers
        getattr(handler, f"do_{method}")()
        head, payload = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(head.split()[1]), json.loads(payload)

    def test_the_grid_has_its_own_switch_that_needs_the_key_the_phrase_and_the_execution_bridge(self):
        from pathlib import Path
        from trading_pro.server import handler_factory
        from trading_pro.service import Service
        with tempfile.TemporaryDirectory() as temp:
            service = Service(str(Path(temp) / "db.sqlite"))

            class Runner:
                autopilot = NS(executor=object())

                def start(self):
                    pass
            cls = handler_factory(service, "secret-key", Runner())
            start = b'{"action":"start","confirm":"ACTIVER LA GRILLE DEMO"}'
            self.assertEqual(self.call(cls, "POST", "/autopilot/grid", start)[0], 403)                     # no operator key
            self.assertFalse(autopilot.get_config(service.store)["grid"]["enabled"])
            self.assertEqual(self.call(cls, "POST", "/autopilot/grid", b'{"action":"start"}', key="secret-key")[0], 409)  # no phrase
            self.assertEqual(self.call(cls, "POST", "/autopilot/grid", b'{"action":"fly"}', key="secret-key")[0], 400)
            code, payload = self.call(cls, "POST", "/autopilot/grid", start, key="secret-key")
            self.assertEqual((code, payload["action"], payload["status"]["grid"]["enabled"]), (200, "start", True))
            self.assertTrue(autopilot.get_config(service.store)["grid"]["enabled"])
            code, payload = self.call(cls, "POST", "/autopilot/grid", b'{"action":"stop"}', key="secret-key")   # stopping needs no phrase
            self.assertEqual((code, payload["status"]["grid"]["enabled"]), (200, False))
            self.assertFalse(service.store.state_get("grid:close_request"))
            service.store.set_killed()                                                                    # an emergency stop is active
            self.assertTrue(service.store.killed(for_grid=True))
            self.call(cls, "POST", "/autopilot/grid", start, key="secret-key")                           # starting is the deliberate act that lifts it
            self.assertFalse(service.store.killed())
            service.store.set_killed("mode_change")
            self.call(cls, "POST", "/autopilot/grid", start, key="secret-key")
            self.assertTrue(service.store.killed())                                                       # that one is not the grid's business: left alone
            self.call(cls, "POST", "/autopilot/grid", b'{"action":"stop_close"}', key="secret-key")
            self.assertFalse(autopilot.get_config(service.store)["grid"]["enabled"])
            self.assertTrue(service.store.state_get("grid:close_request"))                                 # the cycle will be closed
            self.assertIn("autopilot.grid_switched", [e["kind"] for e in service.store.journal.events(20)])
            # without an execution bridge the real grid cannot be started
            cls = handler_factory(service, "secret-key", NS(autopilot=NS(executor=None), start=lambda: None))
            self.assertEqual(self.call(cls, "POST", "/autopilot/grid", start, key="secret-key")[0], 409)
            autopilot.set_config(service.store, {"grid": {"symbols": []}}, author="t")
            cls = handler_factory(service, "secret-key", Runner())
            self.assertEqual(self.call(cls, "POST", "/autopilot/grid", start, key="secret-key")[0], 409)  # no instrument chosen


class CloseRequestTests(RealGridTests):
    def test_the_button_closes_the_open_cycle_and_the_grid_does_not_restart(self):
        self.tick()
        self.assertEqual(self.state()["sent"], 1)
        self.store.state_set("grid:close_request", json.dumps({"author": "t", "at": (self.clock["now"] + timedelta(seconds=5)).isoformat()}))
        autopilot.set_config(self.store, {"grid": {"enabled": False}}, author="t")      # what the "stop and close" button does
        self.tick()
        self.assertEqual(self.broker.closed[-1][1], "grid fermé à la main")
        self.assertIsNone(self.state())
        self.assertEqual(self.store.grid_cycles(kind="real")[0]["reason"], "fermé à la main")
        self.tick(seconds=120)
        self.assertIsNone(self.state())                                                  # switched off: no new cycle

    def test_one_close_request_closes_the_cycle_of_every_instrument_and_never_a_later_one(self):
        autopilot.set_config(self.store, {"grid": {"symbols": ["XAUUSD", "Volatility 10 Index"], "enabled": True}}, author="t")
        self.engine._put("grid:real:XAUUSD", None)
        self.tick()
        self.assertEqual(sorted(json.loads(self.store.state_get(f"grid:real:{s}"))["sent"] for s in ("XAUUSD", "Volatility 10 Index")), [1, 1])
        request_at = (self.clock["now"] + timedelta(seconds=5)).isoformat()
        self.store.state_set("grid:close_request", json.dumps({"author": "t", "at": request_at}))
        self.tick()                                                                   # one pass of the pilot
        self.assertEqual(len(self.broker.closed), 2)                                  # both instruments were closed by the one request
        self.assertTrue(all(c[1] == "grid fermé à la main" for c in self.broker.closed))
        self.assertEqual(self.store.state_get("grid:real:XAUUSD") or "", "")
        self.assertEqual(self.store.state_get("grid:real:Volatility 10 Index") or "", "")
        # a cycle that starts after the request is not closed by it
        self.tick(seconds=130)
        self.assertEqual(len(self.broker.closed), 2)
        self.assertEqual(self.state()["sent"], 1)

    def test_stopping_without_closing_lets_the_open_cycle_end_by_itself(self):
        self.tick()
        autopilot.set_config(self.store, {"grid": {"enabled": False}}, author="t")
        self.broker.reprice(4000.0 - self.step * 1.5)                                    # a step down would add a position ...
        self.tick()
        self.assertEqual(self.state()["sent"], 1)                                        # ... but a stopped grid adds nothing
        self.broker.reprice(4000.0 + 3.0)
        autopilot.set_config(self.store, {"grid": {"close_min_positions": 1}}, author="t")
        self.tick()
        self.assertIsNone(self.state())                                                  # and the cycle closes at gain by itself
        self.assertEqual(self.broker.closed[-1][1], "grid objectif du cycle")


class SeqMT5(ex.AutoMT5):
    """Every order gets its own ticket, as a real terminal gives."""
    counter = 1000

    def order_send(self, request):
        result = super().order_send(request)
        if result is not None and "position" not in request and result.retcode == 10009:
            SeqMT5.counter += 1
            self.positions[-1].ticket = SeqMT5.counter
            result = NS(retcode=10009, order=SeqMT5.counter, deal=SeqMT5.counter + 1, volume=request["volume"])
        return result


class DefaultsAndKeepAwakeTests(unittest.TestCase):
    SYNTH = ("Boom 500 Index", "Crash 500 Index", "Volatility 10 Index", "Drift Switch Index 10", "Drift Switch Index 20", "Drift Switch Index 30")

    def test_the_synthetic_indices_are_pre_filled_and_the_operator_can_change_them(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            per = autopilot.get_config(store)["grid"]["per_symbol"]
            self.assertEqual(set(per), set(self.SYNTH))                              # gold keeps the capital table: no row
            self.assertEqual({k: per[k]["fixed_lot"] for k in per}, {"Volatility 10 Index": 1.0, "Boom 500 Index": 0.5, "Crash 500 Index": 0.5,
                             "Drift Switch Index 10": 0.25, "Drift Switch Index 20": 0.25, "Drift Switch Index 30": 0.25})
            self.assertTrue(all(r["all_days"] and r["window_start"] == "00:00" and r["window_end"] == "23:59" for r in per.values()))
            # an old saved empty table still gets the pre-filled rows; a saved row replaces the pre-filled one
            autopilot.set_config(store, {"grid": {"per_symbol": {}}}, author="t")
            self.assertEqual(set(autopilot.get_config(store)["grid"]["per_symbol"]), set(self.SYNTH))
            autopilot.set_config(store, {"grid": {"per_symbol": {"Boom 500 Index": {"fixed_lot": 3.0, "all_days": True}}}}, author="t")
            grid = autopilot.get_config(store)["grid"]
            self.assertEqual(grid["per_symbol"]["Boom 500 Index"]["fixed_lot"], 3.0)
            self.assertEqual(grid["per_symbol"]["Crash 500 Index"]["fixed_lot"], 0.5)
            effective = G.for_symbol(grid, "Crash 500 Index")
            self.assertEqual((effective["fixed_lot"], effective["days"], effective["window_end"]), (0.5, list(range(7)), "23:59"))
            self.assertTrue(G.session(datetime(2026, 12, 6, 14, 0, tzinfo=UTC), effective)["allow_new"])   # a Sunday afternoon

    def test_rows_saved_with_the_first_pre_filled_lots_move_to_the_new_ones_but_the_operators_own_rows_stay(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            row = lambda lot, **over: {"fixed_lot": lot, "window_start": "00:00", "window_end": "23:59", "hard_close": "23:59", "all_days": True, **over}
            autopilot.set_config(store, {"grid": {"per_symbol": {
                "Boom 500 Index": row(12), "Crash 500 Index": row(25.0), "Volatility 10 Index": row(25, window_end="20:00"),   # the last was edited
                "Drift Switch Index 10": row(7.0)}}}, author="t")                                                               # and this one is the operator's
            per = autopilot.get_config(store)["grid"]["per_symbol"]
            self.assertEqual(per["Boom 500 Index"]["fixed_lot"], 0.5)                       # untouched old row: the new recommendation
            self.assertEqual(per["Crash 500 Index"]["fixed_lot"], 0.5)
            self.assertEqual((per["Volatility 10 Index"]["fixed_lot"], per["Volatility 10 Index"]["window_end"]), (25, "20:00"))   # kept
            self.assertEqual(per["Drift Switch Index 10"]["fixed_lot"], 7.0)                # kept
            self.assertEqual(per["Drift Switch Index 20"]["fixed_lot"], 0.25)               # no saved row: the default
            self.assertEqual(G.merged_per_symbol(None)["Volatility 10 Index"]["fixed_lot"], 1.0)

    def test_a_synthetic_index_runs_a_simulated_cycle_on_a_sunday_with_nothing_to_set(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        symbol = "Crash 500 Index"
        sunday = datetime(2026, 12, 6, 14, 0, tzinfo=UTC)
        slow = base.rising(symbol, end=sunday, n=120)
        clock = {"now": sunday}
        store, pilot, _ = base.build(folder.name, {symbol: slow}, base.FakeProvider(), calendar=lambda: Calm(), clock=lambda: clock["now"])
        autopilot.set_config(store, {"model_variants": ["forced"], "grid": {"symbols": [symbol], "sim_steps": [], "sim_coin": False}}, author="t")
        pilot.executor = FakeBroker(store)                                            # the broker tells the value of a point
        pilot.executor.vpu = 1.0                                                      # about one dollar per point and lot on a synthetic index
        engine = pilot.grid_engine()
        m1 = []
        pilot.fetch = lambda s, timeframe, count: ((m1 if timeframe == "M1" else slow)[-count:], {})
        for n in (1, 2):
            m1[:] = m1_bars(symbol, sunday, [100.0] * n)
            clock["now"] = m1[-1].closed_at + timedelta(seconds=10)
            engine._last_sim.clear()
            engine.tick()
        state = json.loads(store.state_get(f"grid:sim:{symbol}:x1.5"))
        self.assertIsNotNone(state["cycle"])                                          # started on a Sunday, with the pre-filled window
        self.assertEqual(state["cycle"]["lot"], 0.5)                                  # and the pre-filled lot

    def test_the_computer_is_kept_awake_while_the_real_grid_is_on_even_with_the_automatic_orders_off(self):
        from trading_pro.autopilot import AutopilotRunner

        class KeepAwake:
            holding = False

            def set(self, wanted):
                KeepAwake.holding = wanted
                return wanted
        with tempfile.TemporaryDirectory() as temp:
            store, pilot, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            runner = AutopilotRunner(pilot, keep_awake=KeepAwake())
            runner.tick()
            self.assertFalse(KeepAwake.holding)                                       # nothing on: the computer may sleep
            autopilot.set_config(store, {"grid": {"enabled": True}}, author="t")
            runner.tick()
            self.assertTrue(KeepAwake.holding)                                        # the grid is on (mode off): it must not be put to sleep


class CycleThroughTheRealChainTests(ex.Base):
    GROUP = "00000000-0000-0000-0000-0000000000aa"

    def grid_member(self, fake, k, *, lot=0.1, stop_pct=0.15):
        price = fake.symbol_info_tick("XAUUSD").ask
        entries = [(p.price_open, p.volume) for p in fake.positions if p.symbol == "XAUUSD"] + [(price, lot)]
        distance = G.safe_distance(price, abs(price - G.emergency_stop("BUY", entries, 100.0, stop_pct * 10000.0)))
        plan = {"stop_distance": distance, "reward_multiple": G.far_reward(price, distance), "horizon_bars": 1, "max_age_seconds": 36 * 3600}
        limits = Limits(max_daily_loss=0.5, max_open_risk=stop_pct + 0.01, risk_per_trade=0.005, max_positions=7, max_spread=0.0)
        basket = {"id": self.GROUP, "n": 5, "tickets": [p.ticket for p in fake.positions], "member_lot": lot}
        return self.executor(fake).send(self.store, decision_id=f"grid-{k}", symbol="XAUUSD", side="BUY", arm="grid:director", plan=plan,
                                        limits=limits, risk=ex.RISK, ai_spend=0, offset_hours=0.0, now=utcnow(), halt=None,
                                        rationale="grid", basket=basket)

    def test_every_position_of_a_cycle_passes_the_real_chain_not_only_the_first(self):
        fake = SeqMT5()
        reports = [self.grid_member(fake, k) for k in range(5)]
        self.assertEqual([r["state"] for r in reports], ["open"] * 5)              # the capacity check counted the cycle once, not per member
        self.assertEqual(len(fake.positions), 5)
        self.assertEqual({o["basket_id"] for o in self.store.open_orders()}, {self.GROUP})
        self.assertEqual(len(self.store.open_orders()), 5)

    def test_a_single_order_and_a_grid_cycle_can_work_the_same_instrument_with_their_own_risk_caps(self):
        fake = SeqMT5()
        for k in range(3):
            self.assertEqual(self.grid_member(fake, k)["state"], "open")           # the cycle risks 15 % at its emergency stop
        single = self.executor(fake).send(self.store, decision_id="single-1", symbol="XAUUSD", side="BUY", arm="forced:director",
                                          plan=ex.PLAN, limits=Limits(), risk=ex.RISK, ai_spend=0, offset_hours=0.0, now=utcnow(),
                                          halt=None, rationale="single")
        self.assertEqual(single["state"], "open")                                   # the single order's 1 % cap does not count the grid's risk
        again = self.executor(fake).send(self.store, decision_id="single-2", symbol="XAUUSD", side="BUY", arm="forced:director",
                                         plan=ex.PLAN, limits=Limits(), risk=ex.RISK, ai_spend=0, offset_hours=0.0, now=utcnow(),
                                         halt=None, rationale="single")
        self.assertEqual((again["state"], again["code"]), ("refused", "position_open"))   # still one single position per instrument
        self.assertEqual(self.grid_member(fake, 3)["state"], "open")                # and the grid is not held back by the single position
        self.assertEqual(len(fake.positions), 5)

    def test_switching_the_automatic_orders_off_stops_the_single_orders_but_not_the_grid_in_the_real_chain(self):
        fake = SeqMT5()
        self.store.set_killed("mode_change")
        self.assertEqual(self.grid_member(fake, 0)["state"], "open")                  # the grid still sends
        single = self.executor(fake).send(self.store, decision_id="s-1", symbol="XAUUSD", side="BUY", arm="forced:director", plan=ex.PLAN,
                                          limits=Limits(), risk=ex.RISK, ai_spend=0, offset_hours=0.0, now=utcnow(), halt=None, rationale="x")
        self.assertEqual((single["state"], single["code"]), ("refused", "stopped"))   # a single order does not
        self.store.set_killed()                                                       # a real emergency stops the grid as well
        report = self.grid_member(fake, 1)
        self.assertEqual((report["state"], report["code"]), ("refused", "stopped"))

    def test_two_grids_on_two_instruments_fit_under_the_automatic_cap_but_not_under_the_old_one(self):
        # the live case: a gold-like cycle already at its 20 % stop, then a BUY on a spike index (the dangerous side, sized with +50 %)
        def member(fake, symbol, group, k, cap):
            price = fake.symbol_info_tick(symbol).ask
            entries = [(p.price_open, p.volume) for p in fake.positions if p.symbol == symbol] + [(price, 0.1)]
            distance = G.safe_distance(price, abs(price - G.emergency_stop("BUY", entries, 100.0, 0.2 * 10000.0)))
            plan = {"stop_distance": distance, "reward_multiple": G.far_reward(price, distance), "horizon_bars": 1, "max_age_seconds": 3600}
            basket = {"id": group, "n": 5, "tickets": [p.ticket for p in fake.positions if p.symbol == symbol], "member_lot": 0.1}
            return self.executor(fake).send(self.store, decision_id=f"{symbol[:5]}-{k}", symbol=symbol, side="BUY", arm="grid:director",
                                            plan=plan, limits=Limits(max_daily_loss=0.5, max_open_risk=cap, max_spread=0.0), risk=ex.RISK,
                                            ai_spend=0, offset_hours=0.0, now=utcnow(), halt=None, rationale="grid", basket=basket)
        gold, spike = "00000000-0000-0000-0000-0000000000c1", "00000000-0000-0000-0000-0000000000c2"
        old, automatic = 0.2 * 2 + 0.01, G.open_risk_cap({**GRID, "symbols": ["XAUUSD", "Crash 500 Index"], "stop_global_pct": 0.2})
        fake = SeqMT5()
        self.assertEqual(member(fake, "XAUUSD", gold, 0, old)["state"], "open")
        refused = member(fake, "Crash 500 Index", spike, 0, old)
        self.assertEqual((refused["state"], refused["code"]), ("refused", "fixed_lot"))     # what the live journal shows
        self.assertEqual(member(fake, "Crash 500 Index", spike, 1, automatic)["state"], "open")   # the automatic cap lets both work
        self.assertEqual(sorted({p.symbol for p in fake.positions}), ["Crash 500 Index", "XAUUSD"])

    def test_a_second_grid_cycle_on_the_same_instrument_is_still_refused(self):
        fake = SeqMT5()
        self.assertEqual(self.grid_member(fake, 0)["state"], "open")
        other = {"id": "00000000-0000-0000-0000-0000000000bb", "n": 5, "tickets": [], "member_lot": 0.1}
        report = self.executor(fake).send(self.store, decision_id="other-0", symbol="XAUUSD", side="BUY", arm="grid:director",
                                          plan={"stop_distance": 40.0, "reward_multiple": 20.0, "horizon_bars": 1, "max_age_seconds": 3600},
                                          limits=Limits(max_daily_loss=0.5, max_open_risk=0.16, max_spread=0.0), risk=ex.RISK, ai_spend=0,
                                          offset_hours=0.0, now=utcnow(), halt=None, rationale="grid", basket=other)
        self.assertEqual((report["state"], report["code"]), ("refused", "position_open"))


class ExecutorViewTests(ex.Base):
    def test_the_grid_view_gives_the_quote_the_value_per_unit_and_the_positions_of_the_instrument(self):
        fake = ex.AutoMT5()
        fake.positions = [NS(ticket=1, type=0, volume=0.1, price_open=2000.0, price_current=2001.0, sl=1990.0, tp=2100.0, profit=10.0,
                             swap=-0.5, magic=MAGIC, symbol="XAUUSD", time=5),
                          NS(ticket=2, type=1, volume=0.1, price_open=3000.0, sl=3010.0, tp=2900.0, profit=1.0, magic=MAGIC, symbol="OTHER"),
                          NS(ticket=3, type=0, volume=0.1, price_open=2000.0, sl=1.0, tp=3.0, profit=1.0, magic=12345, symbol="XAUUSD")]
        view = self.executor(fake).grid_view("XAUUSD")
        self.assertEqual((view["bid"], view["vpu"], view["equity"]), (2000.0, 100.0, 10000.0))
        self.assertEqual([(p["ticket"], p["side"], p["profit"]) for p in view["positions"]], [(1, "BUY", 9.5)])  # ours only, this instrument only
        self.assertEqual(fake.calls[-1], "shutdown")

    def test_a_far_target_and_the_cycle_lot_pass_the_whole_chain_with_the_cycle_limits(self):
        fake = ex.AutoMT5()
        limits = Limits(max_daily_loss=0.5, max_open_risk=0.19, risk_per_trade=0.005, max_positions=7, max_spread=0.0)
        plan = {"stop_distance": 40.0, "reward_multiple": 20.0, "horizon_bars": 1, "max_age_seconds": 36 * 3600}
        basket = {"id": "00000000-0000-0000-0000-000000000001", "n": 5, "tickets": [], "member_lot": 0.1}
        report = self.executor(fake).send(self.store, decision_id="g1", symbol="XAUUSD", side="BUY", arm="grid:director", plan=plan,
                                          limits=limits, risk=ex.RISK, ai_spend=0, offset_hours=0.0, now=utcnow(), halt=None,
                                          rationale="grid", basket=basket)
        self.assertEqual(report["state"], "open")
        request = fake.sent[0]
        self.assertEqual(request["volume"], 0.1)
        self.assertAlmostEqual(request["price"] - request["sl"], 40.0, places=2)
        self.assertAlmostEqual(request["tp"] - request["price"], 800.0, places=2)   # a target that is never meant to be reached
        self.assertEqual(self.order("g1")["basket_id"], basket["id"])


if __name__ == "__main__":
    unittest.main()

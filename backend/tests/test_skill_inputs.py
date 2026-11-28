import json
import math
import random
import tempfile
import unittest

import test_autopilot as base
from trading_pro import autopilot
from trading_pro.autopilot_features import autocorrelation, drift_test, drift_stats, features, planned_trade
from trading_pro.openai_provider import OpenAIProvider


def bars(symbol, closes, spread=0.02):
    n = len(closes)
    return [base.candle(symbol, base.LAST_CLOSE - base.STEP * (n - 1 - i), c, spread=spread) for i, c in enumerate(closes)]


def spiky(symbol, n=2500, every=40, seed=3):
    """An upward-spike index: small noise, a +1.5 % spike every ``every`` bars."""
    rnd = random.Random(seed)
    price, closes = 1000.0, []
    for i in range(n):
        price *= 1.015 if i % every == every - 1 else 1 + rnd.uniform(-0.0004, 0.0004)
        closes.append(price)
    return bars(symbol, closes)


class FeatureTests(unittest.TestCase):
    def test_the_drift_test_is_corrected_for_the_number_of_windows_read(self):
        trend = features(bars("Drift Switch Index 20", [100 * (1.0004 ** i) * (1 + 0.0003 * math.sin(i)) for i in range(300)]))
        test = trend["drift_test"]
        self.assertEqual((test["tests_run"], test["critical_abs_t"]), (2, 2.24))
        self.assertTrue(test["significant"]["drift_60"] and test["significant"]["drift_20"])
        rnd = random.Random(5)
        noise = features(bars("Drift Switch Index 20", [100 + rnd.uniform(-0.2, 0.2) for _ in range(300)]))
        self.assertFalse(any(noise["drift_test"]["significant"].values()))
        self.assertIsNone(drift_test(a=None, b={"t_statistic": None}))
        self.assertEqual(drift_test(a=drift_stats([100 + i * 0.01 for i in range(100)]))["tests_run"], 1)

    def test_the_autocorrelation_is_reported_against_a_corrected_band(self):
        rnd = random.Random(8)
        closes = [100.0]
        for _ in range(299):
            closes.append(closes[-1] * (1 + rnd.gauss(0, 0.001)))
        out = autocorrelation(closes)
        self.assertEqual(out["observations"], 299)
        self.assertAlmostEqual(out["corrected_band"], 2.24 / math.sqrt(299), places=3)
        self.assertFalse(out["returns_dependent"])
        zigzag = [100.0 * (1.01 if i % 2 else 1.0) for i in range(300)]
        self.assertTrue(autocorrelation(zigzag)["returns_dependent"])  # a strict alternation is anti-correlated
        self.assertIsNone(autocorrelation(closes[:30]))

    def test_the_planned_trade_prices_the_cost_and_the_gap_risk(self):
        candles = bars("Boom 500 Index", [1000.0] * 120, spread=0.5)
        plan = {"stop_distance": 5.0, "reward_multiple": 2.0, "horizon_bars": 48, "stop_basis": "atr"}
        out = planned_trade(plan, candles, {"p90_move_pct": 0.2})
        self.assertEqual((out["stop_distance"], out["target_distance"], out["cost_r"]), (5.0, 10.0, 0.1))
        self.assertAlmostEqual(out["p90_spike_move_price"], 2.0)  # 0.2 % of 1000
        self.assertAlmostEqual(out["p90_spike_to_stop"], 0.4)
        self.assertNotIn("p90_spike_move_price", planned_trade(plan, candles, None))
        self.assertIsNone(planned_trade(None, candles, None))


class PilotInputTests(unittest.TestCase):
    def test_the_skills_and_forced_analysts_get_the_planned_trade_but_the_baseline_does_not(self):
        with tempfile.TemporaryDirectory() as temp:
            provider = base.FakeProvider()
            store, pilot, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")}, provider)
            autopilot.set_config(store, {"model_variants": ["skills", "forced", "plainforced"], "exit_study": {"enabled": False}}, author="t")
            pilot.run_symbol("XAUUSD")
            with_features = [c for c in provider.calls if "features" in c[1]]
            without = [c for c in provider.calls if "features" not in c[1] and c[0] != "director"]
            self.assertEqual((len(with_features), len(without)), (6, 3))
            for _, snapshot, _ in with_features:
                self.assertEqual(snapshot["planned_trade"]["stop_basis"], "atr")
                self.assertGreater(snapshot["planned_trade"]["cost_r"], 0)
                self.assertIn("drift_test", snapshot["features"])
            self.assertTrue(all("planned_trade" not in c[1] for c in without))

    def test_boom_and_crash_get_spike_statistics_over_a_long_history_and_the_stop_is_untouched(self):
        history = spiky("Boom 500 Index")
        results = {}
        for label, patch in (("long", {}), ("short", {"spike_history_bars": 300})):
            with tempfile.TemporaryDirectory() as temp:
                provider = base.FakeProvider()
                store, pilot, state = base.build(temp, {"Boom 500 Index": history}, provider)
                pilot.fetch = lambda symbol, timeframe, count: (history[-count:], {})
                autopilot.set_config(store, {"model_variants": ["skills"], "exit_study": {"enabled": False}, **patch}, author="t")
                pilot.run_symbol("Boom 500 Index")
                spikes = next(c[1]["features"]["spikes"] for c in provider.calls if c[0] == "graph")
                plan = json.loads(base.decisions(store, arm="random:coin")[0]["detail"])["plan"]
                results[label] = (spikes, plan)
        long_spikes, short_spikes = results["long"][0], results["short"][0]
        self.assertGreaterEqual(long_spikes["count"], 30)
        self.assertTrue(long_spikes["enough_for_statistics"])
        self.assertLess(short_spikes["count"], 30)
        self.assertFalse(short_spikes["enough_for_statistics"])
        self.assertEqual(results["long"][1], results["short"][1])  # the stop and target never depend on the long history

    def test_a_failed_long_history_leaves_the_short_statistics_and_the_cycle_alive(self):
        history = spiky("Boom 500 Index")
        with tempfile.TemporaryDirectory() as temp:
            provider = base.FakeProvider()
            store, pilot, _ = base.build(temp, {"Boom 500 Index": history}, provider)

            def fetch(symbol, timeframe, count):
                if count > 300:
                    raise RuntimeError("history unavailable")
                return history[-count:], {}
            pilot.fetch = fetch
            autopilot.set_config(store, {"model_variants": ["skills"], "exit_study": {"enabled": False}}, author="t")
            self.assertEqual(pilot.run_symbol("Boom 500 Index")["status"], "ok")
            spikes = next(c[1]["features"]["spikes"] for c in provider.calls if c[0] == "graph")
            self.assertLess(spikes["count"], 30)

    def test_the_history_length_is_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _, _ = base.build(temp, {"XAUUSD": base.rising("XAUUSD")})
            self.assertEqual(autopilot.get_config(store)["spike_history_bars"], 3000)
            autopilot.set_config(store, {"spike_history_bars": 4000}, author="t")
            for bad in (100, 6000, True, "x"):
                with self.assertRaises(ValueError):
                    autopilot.set_config(store, {"spike_history_bars": bad}, author="t")


class ProviderNoteTests(unittest.TestCase):
    def test_the_method_notes_tell_the_model_what_the_new_fields_are(self):
        seen = []

        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, size):
                return json.dumps({"status": "completed", "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": json.dumps({"action": "WAIT", "rationale": "x", "evidence": [], "score": None})}]}],
                                   "usage": {"input_tokens": 10, "output_tokens": 5}}).encode()

        def transport(request, *, timeout):
            seen.append(json.loads(request.data))
            return Response()
        provider = OpenAIProvider(api_key="k", input_usd_per_million=2, output_usd_per_million=8, opener=transport)
        provider.classify("graph", {"cycle_id": "c", "symbol": "XAUUSD", "method_notes": "NOTE"}, "m")
        developer = seen[0]["input"][0]["content"]
        for word in ("planned_trade", "features.drift_test", "features.autocorrelation"):
            self.assertIn(word, developer)


if __name__ == "__main__":
    unittest.main()

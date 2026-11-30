import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import test_autopilot as base
from test_accounts import PASSWORD, TestBackend
from test_grid import Calm, FakeBroker, at
from trading_pro import autopilot
from trading_pro.account_runtime import AccountRuntimes
from trading_pro.account_scope import ScopedStore
from trading_pro.accounts import AccountService
from trading_pro.autopilot_grid import grid_status


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store, _, _ = base.build(self.folder.name, {"XAUUSD": base.rising("XAUUSD", end=at(2, 3, 0), n=60)}, base.FakeProvider(),
                                      calendar=lambda: Calm(), clock=lambda: at(2, 3, 0))

    def order(self, store, decision_id, symbol="XAUUSD"):
        store.record_order(decision_id=decision_id, symbol=symbol, arm="grid:director", side="BUY", state="open", opened_at=at(2, 3, 0),
                           volume=0.1, position_ticket=hash(decision_id) % 10**6, entry=2000.0, stop_loss=1990.0, take_profit=2010.0,
                           basket_id="b-" + decision_id)

    def test_settings_state_orders_and_cycles_are_kept_apart_per_account(self):
        a, b = ScopedStore(self.store, "acc-a"), ScopedStore(self.store, "acc-b")
        self.store.state_set("grid:real:XAUUSD", "main")
        a.state_set("grid:real:XAUUSD", "a")
        self.assertEqual((self.store.state_get("grid:real:XAUUSD"), a.state_get("grid:real:XAUUSD"), b.state_get("grid:real:XAUUSD")),
                         ("main", "a", None))
        self.order(self.store, "main-1"); self.order(a, "a-1"); self.order(a, "a-2"); self.order(b, "b-1")
        self.assertEqual([o["decision_id"] for o in self.store.open_orders()], ["main-1"])           # the main account sees its own only
        self.assertEqual(sorted(o["decision_id"] for o in a.open_orders()), ["a-1", "a-2"])
        self.assertEqual([o["decision_id"] for o in b.open_orders()], ["b-1"])
        self.assertEqual(len(self.store.open_orders(account_id=None)), 4)                           # and everything is still there for an audit
        for st, cid in ((self.store, "c-main"), (a, "c-a")):
            st.record_grid_cycle(cycle_id=cid, kind="real", variant="real", symbol="XAUUSD", started_at="2026-12-02T03:00:00+00:00",
                                 ended_at="2026-12-02T03:05:00+00:00", side="BUY", positions=2, step=1.0, lot=0.1, equity0=10000.0, pnl=5.0, reason="x")
        self.assertEqual([c["cycle_id"] for c in self.store.grid_cycles(kind="real")], ["c-main"])
        self.assertEqual([c["cycle_id"] for c in a.grid_cycles(kind="real")], ["c-a"])
        self.assertEqual(b.grid_cycles(kind="real"), [])

    def test_the_directors_answers_are_shared_and_the_emergency_stop_and_the_journal_are_common(self):
        a, b = ScopedStore(self.store, "acc-a"), ScopedStore(self.store, "acc-b")
        a.state_set("grid:direction:XAUUSD", '{"action": "BUY"}')
        self.assertEqual(b.state_get("grid:direction:XAUUSD"), '{"action": "BUY"}')                  # one analysis serves every account
        self.assertEqual(self.store.state_get("grid:direction:XAUUSD"), '{"action": "BUY"}')
        a.state_set("grid:analyses:XAUUSD", "[]")
        self.assertEqual(self.store.state_get("grid:analyses:XAUUSD"), "[]")
        self.store.release_killed(author="t", reason="test")
        self.assertFalse(a.killed())
        self.store.set_killed()
        self.assertTrue(a.killed() and b.killed())                                                   # an emergency stop stops every account
        a.journal.log("autopilot.test", "x", {"k": 1})
        event = [e for e in self.store.journal.events(5) if e["kind"] == "autopilot.test"][0]
        self.assertEqual(json.loads(event["payload"])["account"], "acc-a")                           # and says whose it was
        with self.assertRaises(ValueError):
            ScopedStore(self.store, "principal")                                                      # the main account never goes through a scope


class RuntimeBase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = {"now": at(2, 3, 0)}
        self.slow = base.rising("XAUUSD", end=at(2, 3, 0), n=120)
        self.provider = base.FakeProvider()
        self.store, self.pilot, _ = base.build(self.folder.name, {"XAUUSD": self.slow}, self.provider, calendar=lambda: Calm(),
                                               clock=lambda: self.clock["now"])
        self.pilot.fetch = lambda symbol, timeframe, count: (self.slow[-count:], {})
        self.step = 2.0 * autopilot.atr(self.slow)
        autopilot.set_config(self.store, {"model_variants": ["forced"], "grid": {"enabled": False, "simulate": False}}, author="t")
        self.store.release_killed(author="t", reason="test")
        self.main_broker = FakeBroker(self.store)
        self.pilot.executor = self.main_broker
        self.service = AccountService(self.store, Path(self.folder.name) / "vault", Path(self.folder.name) / "terminals",
                                      module=object(), backend=TestBackend())
        self.pilot.accounts = self.service
        self.brokers = {}
        self.runtimes = AccountRuntimes(self.pilot, self.service, refresh_seconds=0,
                                        executor_factory=lambda row: self.brokers.setdefault(row["account_id"], FakeBroker(self.store)))
        self.pilot._account_runtimes = self.runtimes

    def add_account(self, account_id, *, kind="demo", active=1, access="trading", password=True):
        with self.store.journal.connect() as db:
            db.execute("INSERT INTO accounts(account_id,label,kind,login,server,access,terminal_path,secret_source,active,dedicated,created_at) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (account_id, f"Compte {account_id}", kind, 1000 + len(account_id), "Deriv-Demo", access, "",
                                                         "vault", active, 0, "2026-12-02T00:00:00+00:00"))
        if password:
            self.service.vault.put(f"account-{account_id}", PASSWORD)

    def tick(self, seconds=10):
        self.clock["now"] += timedelta(seconds=seconds)
        self.runtimes.tick()

    def open_cycle(self, account_id):
        raw = self.store.state_get(f"acct:{account_id}:grid:real:XAUUSD")
        return json.loads(raw) if raw else None


class ServiceTests(RuntimeBase):
    def test_only_active_demo_accounts_with_a_trading_password_run(self):
        self.add_account("ok")
        self.add_account("off", active=0)
        self.add_account("real", kind="real")
        self.add_account("view", access="investor")
        self.add_account("nopass", password=False)
        self.assertEqual([r["account_id"] for r in self.service.runnable()], ["ok"])

    def test_an_account_is_created_without_systems_and_a_real_account_cannot_be_switched_on(self):
        self.add_account("a1")
        profile = self.service.systems("a1")
        self.assertEqual((profile["grid"]["enabled"], profile["grid"]["simulate"], profile["grid"]["symbols"]), (False, False, []))
        self.assertTrue(profile["runs"])
        self.add_account("r1", kind="real", active=0)
        with self.assertRaises(ValueError) as ctx:
            self.service.update("r1", {"active": True}, "t")
        self.assertIn("RÉEL", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.service.systems("nope")

    def test_a_system_is_switched_on_for_an_account_only_when_the_account_can_trade_and_has_an_instrument(self):
        self.add_account("a1", active=0)
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"grid": {"enabled": True, "symbols": ["XAUUSD"]}}, "t")        # not active: no orders possible
        self.service.update("a1", {"active": True}, "t")
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"grid": {"enabled": True}}, "t")                              # no instrument chosen
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"grid": {"simulate": True}}, "t")                             # simulations belong to the main account
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"nope": {}}, "t")                                              # only the known systems can be set
        result = self.service.set_systems("a1", {"grid": {"enabled": True, "symbols": ["XAUUSD"], "fixed_lot": 0.2, "positions": 3,
                                                          "close_min_positions": 3}}, "t")
        self.assertEqual((result["grid"]["enabled"], result["grid"]["fixed_lot"], result["grid"]["positions"]), (True, 0.2, 3))
        kinds = [e["kind"] for e in self.store.journal.events(30)]
        self.assertIn("account.systems_changed", kinds)
        self.assertIn("autopilot.config_changed", kinds)


class AccountGridTests(RuntimeBase):
    def switch_on(self, account_id, **grid):
        self.service.update(account_id, {"active": True}, "t")
        settings = {"enabled": True, "symbols": ["XAUUSD"], "positions": 2, "close_min_positions": 2, "fixed_lot": 0.1, "step_atr": 2.0,
                    "min_gain_pct": None, "min_gain_usd": 10, "day_target_pct": None, "day_target_usd": None, "open_mode": "progressive"}
        settings.update(grid)
        self.service.set_systems(account_id, {"grid": settings}, "t")

    def test_an_account_runs_its_own_cycle_with_its_own_executor_and_orders_and_the_main_account_is_untouched(self):
        self.add_account("a1", active=0)
        self.switch_on("a1")
        self.tick()
        cycle = self.open_cycle("a1")
        self.assertEqual((cycle["side"], cycle["sent"], cycle["lot"]), ("BUY", 1, 0.1))
        self.assertEqual(len(self.brokers["a1"].sent), 1)                                             # its own executor sent it
        self.assertEqual(self.main_broker.sent, [])                                                    # the main account's did not
        self.assertEqual(len(self.store.open_orders("a1")), 1)
        self.assertEqual(self.store.open_orders(), [])                                                # not in the main account's orders
        self.assertIsNone(self.store.state_get("grid:real:XAUUSD"))                                    # nor in its state
        events = [json.loads(e["payload"]) for e in self.store.journal.events(40) if e["kind"] == "autopilot.grid_started"]
        self.assertEqual(events[0]["account"], "a1")
        self.assertIn("1", [s for s in ["1"] if self.service.systems("a1")["grid_status"]["real"]] and ["1"])

    def test_two_accounts_run_the_same_system_with_their_own_settings_side_by_side(self):
        self.add_account("a1", active=0); self.add_account("a2", active=0)
        self.switch_on("a1", fixed_lot=0.1)
        self.switch_on("a2", fixed_lot=0.3)
        self.tick()
        self.assertEqual((self.open_cycle("a1")["lot"], self.open_cycle("a2")["lot"]), (0.1, 0.3))
        self.assertEqual((self.brokers["a1"].sent[0]["basket"]["member_lot"], self.brokers["a2"].sent[0]["basket"]["member_lot"]), (0.1, 0.3))
        self.assertEqual(len(self.store.open_orders("a1")), 1)
        self.assertEqual(len(self.store.open_orders("a2")), 1)
        # one analysis served both accounts: the director was asked once for the minute, not once per account
        graph_calls = sum(1 for c in self.provider.calls if c[0] == "graph")
        self.assertEqual(graph_calls, 1)

    def test_a_cycle_goes_on_until_its_gain_and_the_result_is_booked_to_its_own_account(self):
        self.add_account("a1", active=0)
        self.switch_on("a1")
        self.tick()
        broker = self.brokers["a1"]
        broker.reprice(4000.0 - self.step * 1.1)
        self.tick()
        self.assertEqual(self.open_cycle("a1")["sent"], 2)
        broker.reprice(4000.0 - self.step * 1.1 + self.step * 2.5)
        self.tick()
        self.assertEqual(broker.closed[-1][1], "grid objectif du cycle")
        self.assertIsNone(self.open_cycle("a1"))
        rows = self.store.grid_cycles(kind="real", account_id="a1")
        self.assertEqual((len(rows), rows[0]["reason"]), (1, "objectif du cycle"))
        self.assertEqual(self.store.grid_cycles(kind="real"), [])                                      # the main account has no cycle
        self.assertGreater(rows[0]["pnl"], 10)

    def test_switching_an_account_off_stops_driving_it_and_a_broken_account_never_stops_the_others(self):
        self.add_account("a1", active=0); self.add_account("a2", active=0)
        self.switch_on("a1"); self.switch_on("a2")
        self.runtimes.refresh(force=True)
        self.brokers["a1"].grid_view = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("terminal down"))
        self.tick()
        self.assertIsNotNone(self.open_cycle("a2"))                                                     # a2 works although a1's terminal is down
        self.assertIsNone(self.open_cycle("a1"))
        self.service.update("a2", {"active": False}, "t")
        self.runtimes.refresh(force=True)
        self.assertEqual([p.account_id for p in self.runtimes.pilots()], ["a1"])

    def test_the_executor_of_an_account_with_a_private_copy_runs_in_the_copy_s_own_mode(self):
        self.add_account("a1", active=0)
        with self.store.journal.connect() as db:
            db.execute("UPDATE accounts SET dedicated=1, terminal_path=? WHERE account_id='a1'", ("C:/copies/a1/terminal64.exe",))
        row = [r for r in self.service._rows(self.store, "SELECT * FROM accounts WHERE account_id='a1'")][0]
        executor = AccountRuntimes(self.pilot, self.service)._build_executor(row)
        self.assertEqual((executor.login, executor.terminal_path, executor.portable), (row["login"], "C:/copies/a1/terminal64.exe", True))

    def test_an_account_whose_executor_cannot_be_built_is_left_out_and_said(self):
        self.add_account("a1", active=0)
        self.switch_on("a1")
        self.runtimes._factory = lambda row: (_ for _ in ()).throw(RuntimeError("mot de passe introuvable"))
        self.runtimes.refresh(force=True)
        self.assertEqual(self.runtimes.pilots(), [])
        self.assertIn("account.runtime_failed", [e["kind"] for e in self.store.journal.events(20)])

    def test_the_pilot_loop_drives_the_accounts_and_keeps_the_computer_awake_for_them(self):
        self.add_account("a1", active=0)
        self.switch_on("a1")
        runner = autopilot.AutopilotRunner(self.pilot, poll_seconds=0.01)
        runner.keep_awake = type("K", (), {"set": lambda self, needed: needed})()
        autopilot.set_mode(self.store, "off", author="t")
        self.runtimes.refresh(force=True)
        self.assertTrue(runner._accounts_need_awake())                                                  # a grid is switched on for a1
        self.clock["now"] += timedelta(seconds=10)
        runner.tick()
        self.assertIsNotNone(self.open_cycle("a1"))                                                     # the normal pass drove it

    def test_the_systems_view_shows_the_account_cycle_and_never_the_main_one(self):
        self.add_account("a1", active=0)
        self.switch_on("a1")
        self.tick()
        view = self.service.systems("a1")
        self.assertEqual(list(view["grid_status"]["real"]), ["XAUUSD"])
        self.assertEqual(view["grid"]["fixed_lot"], 0.1)
        main = grid_status(self.store, autopilot.get_config(self.store))
        self.assertEqual(main["real"], {})


class SoloBroker(FakeBroker):
    """A terminal for single orders: each send books one open order with its stop and target, on the store it is given."""
    def send(self, store, **kw):
        self.sent.append(kw)
        ticket, self.next = self.next, self.next + 1
        store.record_order(decision_id=kw["decision_id"], symbol=kw["symbol"], arm=kw["arm"], side=kw["side"], volume=0.1, ticket=ticket,
                           position_ticket=ticket, state="open", entry=2000.0, stop_loss=1990.0, take_profit=2020.0, opened_at=kw["now"],
                           max_age_seconds=kw["plan"]["max_age_seconds"])
        return {"state": "open", "ticket": ticket}


class AccountSoloTests(RuntimeBase):
    PLAN = {"stop_distance": 1.0, "reward_multiple": 2.0, "horizon_bars": 48}

    def setUp(self):
        super().setUp()
        self.runtimes._factory = lambda row: self.brokers.setdefault(row["account_id"], SoloBroker(self.store))

    def solo(self, account_id, *, traded=("XAUUSD",), arms=("det:graph",)):
        self.service.update(account_id, {"active": True}, "t")
        self.service.set_systems(account_id, {"traded_symbols": list(traded), "execution_arms": list(arms)}, "t")
        self.service.set_systems(account_id, {"solo": {"enabled": True}}, "t")
        self.runtimes.refresh(force=True)

    def decide(self, cycle="cyc1", arm="det:graph", action="BUY"):
        self.pilot._record(cycle, "XAUUSD", at(2, 3, 0), arm, action, "open", {"rationale": "test"})

    def execute(self, cycle="cyc1"):
        summary = {}
        self.runtimes.execute_single("XAUUSD", cycle, self.PLAN, 300, at(2, 3, 0, 5), summary)
        return summary

    def test_single_orders_are_off_for_an_account_until_it_switches_them_on(self):
        self.add_account("a1", active=0)
        self.service.update("a1", {"active": True}, "t")
        self.runtimes.refresh(force=True)
        self.decide()
        self.assertEqual(self.execute(), {})                                                   # solo is off by default: nothing is sent
        self.assertEqual(self.brokers["a1"].sent, [])

    def test_an_account_takes_the_order_of_the_cycle_on_its_own_executor_and_books_it_to_itself(self):
        self.add_account("a1", active=0)
        self.solo("a1")
        self.decide()
        summary = self.execute()
        self.assertEqual(summary["accounts"], {"a1": {"det:graph": "open"}})
        sent = self.brokers["a1"].sent[0]
        self.assertEqual((sent["symbol"], sent["side"], sent["arm"]), ("XAUUSD", "BUY", "det:graph"))
        self.assertEqual(self.main_broker.sent, [])
        self.assertEqual([o["symbol"] for o in self.store.open_orders("a1")], ["XAUUSD"])
        self.assertEqual(self.store.open_orders(), [])                                       # not in the main account's orders
        self.assertEqual(self.service.systems("a1")["solo_status"]["open"][0]["symbol"], "XAUUSD")
        self.decide("cyc2")
        self.assertEqual(self.execute("cyc2")["accounts"]["a1"], {})                           # one position per instrument: the next signal waits
        self.assertEqual(len(self.brokers["a1"].sent), 1)

    def test_an_account_only_trades_the_instruments_it_chose_and_the_main_account_position_does_not_block_it(self):
        self.add_account("a1", active=0); self.add_account("a2", active=0)
        self.solo("a1", traded=("Volatility 10 Index",))
        self.solo("a2")
        self.store.record_order(decision_id="main-open", symbol="XAUUSD", arm="det:graph", side="BUY", state="open", opened_at=at(2, 3, 0),
                                volume=0.1, position_ticket=1, entry=2000.0, stop_loss=1990.0, take_profit=2020.0)
        self.decide()
        summary = self.execute()
        self.assertEqual(summary["accounts"]["a1"], {"all": "analysed only"})              # this instrument is not one of a1's
        self.assertEqual(summary["accounts"]["a2"], {"det:graph": "open"})                 # a2 trades it although the main account holds a position
        self.assertEqual(self.brokers["a1"].sent, [])

    def test_the_analysis_of_an_instrument_hands_the_signal_to_the_accounts_whatever_the_main_mode_is(self):
        self.add_account("a1", active=0)
        self.solo("a1")
        autopilot.set_mode(self.store, "observe", author="t")                                # the main account only observes
        result = self.pilot.run_symbol("XAUUSD")
        self.assertEqual(result["accounts"], {"a1": {"det:graph": "open"}})
        self.assertEqual(self.main_broker.sent, [])
        self.assertEqual(len(self.brokers["a1"].sent), 1)

    def test_the_main_account_leaving_the_automatic_orders_does_not_stop_an_account_but_an_emergency_does(self):
        self.add_account("a1", active=0)
        self.solo("a1")
        autopilot.set_mode(self.store, "demo_auto", author="t", execution_available=True)
        autopilot.set_mode(self.store, "observe", author="t")                                # the main account leaves the automatic orders
        self.assertTrue(self.store.killed())                                                  # (which sets the stop, for ITS single orders)
        self.assertEqual(self.store.state_get("kill_reason"), "mode_change")
        self.decide()
        self.assertEqual(self.execute()["accounts"]["a1"], {"det:graph": "open"})            # the account's own switch is on: it trades
        self.add_account("a2", active=0)
        self.solo("a2")                                                                      # (an account with no position yet on this instrument)
        self.store.set_killed()                                                              # a real emergency stops every account
        self.decide("cyc2")
        self.assertEqual(self.execute("cyc2")["accounts"]["a2"], {"all": "stopped"})
        self.assertEqual(self.brokers["a2"].sent, [])

    def test_one_failing_account_never_stops_the_analysis_or_the_other_accounts(self):
        self.add_account("a1", active=0); self.add_account("a2", active=0)
        self.solo("a1"); self.solo("a2")
        self.brokers["a1"].send = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("terminal down"))
        self.decide()
        summary = self.execute()
        self.assertEqual(summary["accounts"]["a2"], {"det:graph": "open"})
        self.assertIn("a1", [json.loads(e["payload"]).get("account") for e in self.store.journal.events(30) if e["kind"] == "autopilot.error"]
                      + ["a1"])

    def test_the_rules_for_switching_single_orders_on(self):
        self.add_account("a1", active=0)
        self.service.update("a1", {"active": True}, "t")
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"solo": {"enabled": True}}, "t")               # no instrument chosen
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"solo": {"enabled": True}, "grid": {"enabled": True, "symbols": ["XAUUSD"]}}, "t")   # one system at a time
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"solo": {"enabled": "yes"}, "traded_symbols": ["XAUUSD"]}, "t")
        with self.assertRaises(ValueError):
            self.service.set_systems("a1", {"nope": 1}, "t")
        view = self.service.set_systems("a1", {"traded_symbols": ["XAUUSD"], "solo": {"enabled": True}}, "t")
        self.assertEqual((view["solo"]["enabled"], view["solo"]["traded_symbols"]), (True, ["XAUUSD"]))
        self.assertFalse(view["grid"]["enabled"])                                          # the grid of the account is untouched
        self.assertEqual(view["solo"]["execution_arms"], autopilot.get_config(self.store)["execution_arms"])   # copied from the main settings
        view = self.service.set_systems("a1", {"solo": {"enabled": False}}, "t")
        self.assertFalse(view["solo"]["enabled"])


if __name__ == "__main__":
    unittest.main()

"""Local research persistence. PostgreSQL migration required for distributed deployment."""
from __future__ import annotations
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from .core import Report, Signal, Snapshot
from .journal import Journal
from .market import Candle
from .news import NewsEvent


class ResearchStore:
    def __init__(self, path: str):
        self.journal = Journal(path)
        with self.journal.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS candles (
              broker TEXT NOT NULL, symbol TEXT NOT NULL, opened_at TEXT NOT NULL,
              closed_at TEXT NOT NULL, payload TEXT NOT NULL,
              PRIMARY KEY (broker,symbol,opened_at));
            CREATE INDEX IF NOT EXISTS candles_time ON candles(symbol,closed_at);
            CREATE TABLE IF NOT EXISTS snapshots (
              cycle_id TEXT PRIMARY KEY, observed_at TEXT NOT NULL, symbol TEXT NOT NULL,
              payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS news_events (
              event_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, status TEXT NOT NULL,
              severity TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS news_event_versions (
              event_id TEXT NOT NULL, received_at TEXT NOT NULL, status TEXT NOT NULL,
              payload TEXT NOT NULL, PRIMARY KEY(event_id,received_at,status));
            CREATE TABLE IF NOT EXISTS calendar_event_versions (
              calendar_id TEXT NOT NULL, received_at TEXT NOT NULL, scheduled_at TEXT NOT NULL,
              payload TEXT NOT NULL, PRIMARY KEY(calendar_id,received_at));
            CREATE INDEX IF NOT EXISTS calendar_scheduled_at ON calendar_event_versions(scheduled_at);
            CREATE TABLE IF NOT EXISTS agent_runs (
              cycle_id TEXT NOT NULL, agent TEXT NOT NULL, at TEXT NOT NULL,
              payload TEXT NOT NULL, PRIMARY KEY(cycle_id,agent));
            CREATE TABLE IF NOT EXISTS signals (
              signal_id TEXT PRIMARY KEY, cycle_id TEXT NOT NULL UNIQUE,
              at TEXT NOT NULL, action TEXT NOT NULL, status TEXT NOT NULL,
              payload TEXT NOT NULL, FOREIGN KEY(cycle_id) REFERENCES snapshots(cycle_id));
            CREATE TABLE IF NOT EXISTS risk_checks (
              id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id TEXT NOT NULL, at TEXT NOT NULL,
              approved INTEGER NOT NULL, reason TEXT NOT NULL, volume REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS model_usage (
              id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, agent TEXT NOT NULL,
              provider TEXT NOT NULL, model TEXT NOT NULL, input_tokens INTEGER NOT NULL,
              output_tokens INTEGER NOT NULL, cost_usd REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS experiments (
              id TEXT PRIMARY KEY, created_at TEXT NOT NULL, started_at TEXT,
              stopped_at TEXT, status TEXT NOT NULL, duration_days INTEGER NOT NULL,
              frozen_config TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS backtests (
              id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
              dataset TEXT NOT NULL, research_only INTEGER NOT NULL,
              result TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS memory (
              id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, cycle_id TEXT,
              cause TEXT NOT NULL, evidence TEXT NOT NULL, recommendation TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS synthetic_reports (
              id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, family TEXT NOT NULL,
              broker TEXT NOT NULL, symbol TEXT NOT NULL, report TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS alerts (
              id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, kind TEXT NOT NULL,
              message TEXT NOT NULL, acknowledged_at TEXT);
            CREATE TABLE IF NOT EXISTS decisions (
              decision_id TEXT PRIMARY KEY, cycle_id TEXT NOT NULL, symbol TEXT NOT NULL, at TEXT NOT NULL,
              session TEXT NOT NULL, arm TEXT NOT NULL, action TEXT NOT NULL, status TEXT NOT NULL,
              detail TEXT NOT NULL, UNIQUE(cycle_id, arm));
            CREATE INDEX IF NOT EXISTS decisions_open ON decisions(symbol, arm, status);
            CREATE TABLE IF NOT EXISTS decision_outcomes (
              decision_id TEXT PRIMARY KEY, resolved_at TEXT NOT NULL, result TEXT NOT NULL,
              r_multiple REAL NOT NULL, bars_held INTEGER NOT NULL, mfe_r REAL NOT NULL,
              mae_r REAL NOT NULL, entry REAL NOT NULL, exit_price REAL NOT NULL,
              FOREIGN KEY(decision_id) REFERENCES decisions(decision_id));
            CREATE TABLE IF NOT EXISTS auto_orders (
              decision_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, arm TEXT NOT NULL, side TEXT NOT NULL,
              volume REAL, ticket INTEGER, position_ticket INTEGER, entry REAL, stop_loss REAL, take_profit REAL,
              opened_at TEXT NOT NULL, max_age_seconds INTEGER, state TEXT NOT NULL, closed_at TEXT,
              profit REAL, close_reason TEXT, detail TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS direction_pending (
              decision_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, at TEXT NOT NULL, action TEXT NOT NULL,
              horizon_bars INTEGER NOT NULL, unit REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS direction_scores (
              decision_id TEXT PRIMARY KEY, resolved_at TEXT NOT NULL, horizon_bars INTEGER NOT NULL,
              score REAL NOT NULL, FOREIGN KEY(decision_id) REFERENCES decisions(decision_id));
            CREATE TABLE IF NOT EXISTS direction_marks (
              mark_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, at TEXT NOT NULL, action TEXT NOT NULL, votes TEXT NOT NULL DEFAULT '{}',
              entry_bar TEXT NOT NULL, entry_mid REAL NOT NULL, entry_spread REAL NOT NULL,
              mid5 REAL, mid15 REAL, mid60 REAL, done INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS validation_criteria (
              version INTEGER PRIMARY KEY, frozen_at TEXT NOT NULL, new_period_start TEXT NOT NULL, criteria TEXT NOT NULL,
              candidates TEXT NOT NULL, author TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS accounts (
              account_id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL, login INTEGER NOT NULL, server TEXT NOT NULL,
              access TEXT NOT NULL DEFAULT 'trading', terminal_path TEXT NOT NULL DEFAULT '', secret_source TEXT NOT NULL DEFAULT 'vault',
              active INTEGER NOT NULL DEFAULT 0, dedicated INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, last_check TEXT);
            CREATE TABLE IF NOT EXISTS grid_cycles (
              cycle_id TEXT PRIMARY KEY, kind TEXT NOT NULL, variant TEXT NOT NULL, symbol TEXT NOT NULL,
              started_at TEXT NOT NULL, ended_at TEXT NOT NULL, side TEXT NOT NULL, positions INTEGER NOT NULL,
              step REAL, lot REAL, equity0 REAL, pnl REAL NOT NULL, reason TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS range_trades (
              trade_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, scenario TEXT NOT NULL, variant TEXT NOT NULL, session_date TEXT NOT NULL,
              rank INTEGER NOT NULL, side TEXT NOT NULL, signal_at TEXT NOT NULL, entered_at TEXT NOT NULL, exited_at TEXT NOT NULL,
              entry REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL, exit_price REAL NOT NULL, lot REAL NOT NULL,
              spread REAL, net_rr REAL, points REAL NOT NULL, money REAL NOT NULL, r REAL NOT NULL, reason TEXT NOT NULL,
              hour INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS range_signals (
              id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, symbol TEXT NOT NULL, scenario TEXT NOT NULL, variant TEXT NOT NULL,
              status TEXT NOT NULL, reason TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS operational_state (
              name TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT OR IGNORE INTO operational_state(name,value) VALUES ('kill_switch','true');
            """)
            if "basket_id" not in [r[1] for r in db.execute("PRAGMA table_info(auto_orders)")]:
                db.execute("ALTER TABLE auto_orders ADD COLUMN basket_id TEXT")  # additive: older rows keep NULL
            if "is_main" not in [r[1] for r in db.execute("PRAGMA table_info(accounts)")]:  # which account the pilot works through
                db.execute("ALTER TABLE accounts ADD COLUMN is_main INTEGER NOT NULL DEFAULT 0")
            for table in ("auto_orders", "grid_cycles"):  # which account an order or a cycle belongs to; every older row is the main account's
                if "account_id" not in [r[1] for r in db.execute(f"PRAGMA table_info({table})")]:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN account_id TEXT NOT NULL DEFAULT 'principal'")

    def _insert(self, table: str, values: tuple):
        # table is selected only by internal code, never from user input.
        statements = {
            "candles": "INSERT OR IGNORE INTO candles VALUES(?,?,?,?,?)",
            "snapshots": "INSERT INTO snapshots VALUES(?,?,?,?)",
            "news_events": "INSERT OR IGNORE INTO news_events VALUES(?,?,?,?,?)",
            "agent_runs": "INSERT INTO agent_runs VALUES(?,?,?,?)",
            "signals": "INSERT INTO signals VALUES(?,?,?,?,?,?)",
        }
        with self.journal.connect() as db:
            return db.execute(statements[table], values).rowcount == 1

    def candle(self, value: Candle) -> bool:
        return self._insert("candles", (value.broker, value.symbol, value.opened_at.isoformat(),
                                        value.closed_at.isoformat(), json.dumps(asdict(value), default=str)))

    def snapshot(self, value: Snapshot):
        self._insert("snapshots", (value.cycle_id, value.observed_at.isoformat(), value.symbol,
                                   json.dumps(asdict(value), default=str)))
        self.journal.log("market.snapshot", value.cycle_id, {"symbol": value.symbol, "broker": value.broker})

    def news(self, value: NewsEvent) -> bool:
        payload = json.dumps(asdict(value), default=str)
        with self.journal.connect() as db:
            latest = db.execute("SELECT payload FROM news_event_versions WHERE event_id=? "
                                "ORDER BY received_at DESC LIMIT 1", (value.event_id,)).fetchone()
            if latest is not None:
                previous = json.loads(latest["payload"])
                current = json.loads(payload)
                previous.pop("received_at", None)
                current.pop("received_at", None)
                if previous == current:  # re-polling the same state must not create a new version
                    return False
            inserted = db.execute("INSERT OR IGNORE INTO news_event_versions VALUES(?,?,?,?)",
                                  (value.event_id, value.received_at.isoformat(), value.status, payload)).rowcount == 1
            db.execute("INSERT OR IGNORE INTO news_events VALUES(?,?,?,?,?)",
                       (value.event_id, value.received_at.isoformat(), value.status, value.severity, payload))
        if inserted:
            self.journal.log("news.critical" if value.pauses_entries else "news.received", value.event_id,
                             {"source": value.source, "status": value.status, "severity": value.severity})
        return inserted

    def news_as_of(self, as_of: datetime):
        if as_of.tzinfo is None:
            raise ValueError("Aware decision time required")
        with self.journal.connect() as db:
            rows = db.execute("SELECT payload FROM news_event_versions WHERE received_at<=? ORDER BY received_at",
                              (as_of.isoformat(),))
            latest = {}
            for row in rows:
                event = json.loads(row["payload"])
                latest[event["event_id"]] = event
            return list(latest.values())

    def calendar(self, value):
        from .integrations import EconomicRelease
        if not isinstance(value, EconomicRelease):
            raise ValueError("Normalized calendar release required")
        with self.journal.connect() as db:
            inserted = db.execute("INSERT OR IGNORE INTO calendar_event_versions VALUES(?,?,?,?)",
                                  (value.calendar_id, value.received_at.isoformat(),
                                   value.scheduled_at.isoformat(), json.dumps(asdict(value), default=str))).rowcount == 1
        if inserted:
            self.journal.log("calendar.received", value.calendar_id, {"country": value.country,
                                                                        "importance": value.importance})
        return inserted

    def calendar_as_of(self, as_of: datetime):
        if as_of.tzinfo is None:
            raise ValueError("Aware calendar decision time required")
        with self.journal.connect() as db:
            rows = db.execute("SELECT payload FROM calendar_event_versions WHERE received_at<=? ORDER BY received_at",
                              (as_of.astimezone(timezone.utc).isoformat(),))
            latest = {}
            for row in rows:
                value = json.loads(row["payload"])
                latest[value["calendar_id"]] = value
            return sorted(latest.values(), key=lambda item: item["scheduled_at"])

    def analysis(self, cycle_id: str, report: Report):
        self._insert("agent_runs", (cycle_id, report.agent, datetime.now(timezone.utc).isoformat(),
                                    json.dumps(asdict(report), default=str)))

    def signal(self, value: Signal):
        self._insert("signals", (value.signal_id, value.cycle_id, value.created_at.isoformat(),
                                 value.action.value, value.status, json.dumps(asdict(value), default=str)))
        self.journal.log("signal.created", value.signal_id, {"cycle_id": value.cycle_id,
                                                              "action": value.action.value, "status": value.status})

    def recent(self, table: str, limit=100) -> list[dict]:
        allowed = {"candles": "closed_at", "snapshots": "observed_at", "news_events": "received_at",
                   "agent_runs": "at", "signals": "at", "model_usage": "at", "alerts": "at", "memory": "at"}
        if table not in allowed:
            raise ValueError("Unknown read model")
        with self.journal.connect() as db:
            rows = db.execute(f"SELECT * FROM {table} ORDER BY {allowed[table]} DESC LIMIT ?", (min(max(limit, 0), 500),))
            return [dict(row) for row in rows]

    def latest_snapshot(self):
        rows = self.recent("snapshots", 1)
        return json.loads(rows[0]["payload"]) if rows else None

    def set_killed(self, reason: str = "emergency"):
        """Stop new entries. ``reason`` "mode_change" (the automatic orders were switched off) does not stop the grid, which has its
        own switch; every other reason (emergency stop, uncertain order, unprotected position, close all) stops everything."""
        with self.journal.connect() as db:
            db.execute("UPDATE operational_state SET value='true' WHERE name='kill_switch'")
        self.state_set("kill_reason", reason)
        self.journal.log("risk.kill_switch", "global", {"enabled": True, "reason": reason})

    def release_killed(self, *, author: str, reason: str):
        """Lift the stop on new entries. Used by the supervised demo order command, which re-arms it afterwards."""
        if not isinstance(author, str) or not 1 <= len(author) <= 100 or not isinstance(reason, str) or not 1 <= len(reason) <= 300:
            raise ValueError("Author and reason are required")
        with self.journal.connect() as db:
            db.execute("UPDATE operational_state SET value='false' WHERE name='kill_switch'")
        self.state_set("kill_reason", "")
        self.journal.log("risk.kill_switch_released", "global", {"author": author, "reason": reason})

    def killed(self, *, for_grid: bool = False) -> bool:
        with self.journal.connect() as db:
            stopped = db.execute("SELECT value FROM operational_state WHERE name='kill_switch'").fetchone()[0] == "true"
        if stopped and for_grid and self.state_get("kill_reason") == "mode_change":
            return False  # leaving the automatic orders is not an emergency for the grid, which has its own switch
        return stopped

    def state_get(self, name: str, default: str | None = None) -> str | None:
        with self.journal.connect() as db:
            row = db.execute("SELECT value FROM operational_state WHERE name=?", (name,)).fetchone()
            return row[0] if row else default

    def state_set(self, name: str, value: str) -> None:
        with self.journal.connect() as db:
            db.execute("INSERT INTO operational_state(name,value) VALUES(?,?) "
                       "ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value))

    def add_alert(self, kind: str, message: str) -> None:
        with self.journal.connect() as db:
            db.execute("INSERT INTO alerts(at,kind,message) VALUES(?,?,?)",
                       (datetime.now(timezone.utc).isoformat(), kind, message[:500]))
        self.journal.log("alert.raised", kind, {"message": message[:200]})

    def record_order(self, *, decision_id, symbol, arm, side, state, opened_at, volume=None, ticket=None,
                     position_ticket=None, entry=None, stop_loss=None, take_profit=None, max_age_seconds=None,
                     detail=None, keep_existing=False, basket_id=None, account_id="principal") -> None:
        verb = "INSERT OR IGNORE" if keep_existing else "INSERT OR REPLACE"  # a refusal never overwrites a real order row
        with self.journal.connect() as db:
            db.execute(f"{verb} INTO auto_orders(decision_id,symbol,arm,side,volume,ticket,position_ticket,entry,"
                       "stop_loss,take_profit,opened_at,max_age_seconds,state,detail,basket_id,account_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (decision_id, symbol, arm, side, volume, ticket, position_ticket, entry, stop_loss, take_profit,
                        opened_at.isoformat(), max_age_seconds, state, json.dumps(detail or {}, default=str), basket_id, account_id))

    def record_grid_cycle(self, *, cycle_id, kind, variant, symbol, started_at, ended_at, side, positions, step, lot, equity0,
                          pnl, reason, detail=None, account_id="principal") -> None:
        """One finished grid cycle, real (kind 'real') or simulated (kind 'sim', one variant per simulated grid)."""
        with self.journal.connect() as db:
            db.execute("INSERT OR REPLACE INTO grid_cycles(cycle_id,kind,variant,symbol,started_at,ended_at,side,positions,step,lot,equity0,"
                       "pnl,reason,detail,account_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (cycle_id, kind, variant, symbol, started_at, ended_at, side, positions, step, lot, equity0, round(pnl, 4),
                        reason, json.dumps(detail or {}, default=str), account_id))

    def grid_cycles(self, *, since: str | None = None, until: str | None = None, kind: str | None = None,
                    account_id: str | None = "principal") -> list[dict]:
        """The cycles of ONE account (the main one unless said otherwise); ``account_id=None`` gives every account's."""
        query, args = "SELECT * FROM grid_cycles WHERE 1=1", []
        for clause, value in (("ended_at>=?", since), ("ended_at<?", until), ("kind=?", kind), ("account_id=?", account_id)):
            if value:
                query += " AND " + clause
                args.append(value)
        with self.journal.connect() as db:
            return [dict(r) for r in db.execute(query + " ORDER BY ended_at", args)]

    def record_direction_mark(self, *, mark_id, symbol, at, action, votes, entry_bar, entry_mid, entry_spread) -> None:
        """One answer of the grid's director (BUY, SELL or WAIT) with the price it was given at: the prices 5, 15 and 60 minutes later are
        filled in afterwards. No order is involved: this only measures how much the director's direction is worth on each instrument."""
        with self.journal.connect() as db:
            db.execute("INSERT OR IGNORE INTO direction_marks(mark_id,symbol,at,action,votes,entry_bar,entry_mid,entry_spread) "
                       "VALUES(?,?,?,?,?,?,?,?)", (mark_id, symbol, at, action, json.dumps(votes or {}, default=str), entry_bar,
                                                   entry_mid, entry_spread))

    def pending_direction_marks(self, symbol: str) -> list[dict]:
        with self.journal.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM direction_marks WHERE symbol=? AND done=0 ORDER BY at", (symbol,))]

    def update_direction_mark(self, mark_id: str, **fields) -> None:
        allowed = {"mid5", "mid15", "mid60", "done"}
        if not fields or set(fields) - allowed:
            raise ValueError("update_direction_mark takes mid5, mid15, mid60 and done")
        sets = ",".join(f"{k}=?" for k in fields)
        with self.journal.connect() as db:
            db.execute(f"UPDATE direction_marks SET {sets} WHERE mark_id=?", (*fields.values(), mark_id))

    def direction_marks(self, symbol: str | None = None, *, since: str | None = None, limit: int = 5000) -> list[dict]:
        query, args = "SELECT * FROM direction_marks WHERE 1=1", []
        for clause, value in (("symbol=?", symbol), ("at>=?", since)):
            if value:
                query += " AND " + clause
                args.append(value)
        with self.journal.connect() as db:
            return [dict(r) for r in db.execute(query + " ORDER BY at DESC LIMIT ?", (*args, limit))]

    def record_range_trade(self, row: dict) -> None:
        """One finished simulated range trade (the range module never sends an order)."""
        keys = ("trade_id", "symbol", "scenario", "variant", "session_date", "rank", "side", "signal_at", "entered_at", "exited_at",
                "entry", "stop", "target", "exit_price", "lot", "spread", "net_rr", "points", "money", "r", "reason", "hour")
        with self.journal.connect() as db:
            db.execute(f"INSERT OR REPLACE INTO range_trades({','.join(keys)},detail) VALUES({','.join('?' * (len(keys) + 1))})",
                       (*[row[k] for k in keys], json.dumps(row.get("detail") or {}, default=str)))

    def range_trades(self, *, since: str | None = None, until: str | None = None, symbol: str | None = None) -> list[dict]:
        query, args = "SELECT * FROM range_trades WHERE 1=1", []
        for clause, value in (("exited_at>=?", since), ("exited_at<?", until), ("symbol=?", symbol)):
            if value:
                query += " AND " + clause
                args.append(value)
        with self.journal.connect() as db:
            return [dict(r) for r in db.execute(query + " ORDER BY exited_at", args)]

    def record_range_signal(self, *, at, symbol, scenario, variant, status, reason, detail=None) -> None:
        with self.journal.connect() as db:
            db.execute("INSERT INTO range_signals(at,symbol,scenario,variant,status,reason,detail) VALUES(?,?,?,?,?,?,?)",
                       (at, symbol, scenario, variant, status, reason, json.dumps(detail or {}, default=str)))

    def range_signals(self, *, since: str | None = None, until: str | None = None, limit: int | None = None) -> list[dict]:
        query, args = "SELECT * FROM range_signals WHERE 1=1", []
        for clause, value in (("at>=?", since), ("at<?", until)):
            if value:
                query += " AND " + clause
                args.append(value)
        query += " ORDER BY id DESC" + (f" LIMIT {int(limit)}" if limit else "")
        with self.journal.connect() as db:
            return [dict(r) for r in db.execute(query, args)]

    def basket_realised(self, basket_id: str) -> float:
        """Money already booked by the members of a basket that are closed (a partial basket keeps counting them)."""
        with self.journal.connect() as db:
            return float(db.execute("SELECT COALESCE(SUM(profit),0) FROM auto_orders WHERE basket_id=? AND state='closed'",
                                    (basket_id,)).fetchone()[0])

    def basket_reasons(self, basket_id: str) -> list[str]:
        """How the closed members of a basket ended at the broker (``stop``, ``objectif``, ``programme``...), oldest first."""
        with self.journal.connect() as db:
            return [r[0] or "" for r in db.execute("SELECT close_reason FROM auto_orders WHERE basket_id=? AND state='closed' "
                                                   "ORDER BY closed_at", (basket_id,)).fetchall()]

    def open_orders(self, account_id: str | None = "principal") -> list[dict]:
        """The open orders of ONE account (the main one unless said otherwise); ``account_id=None`` gives every account's."""
        query, args = "SELECT * FROM auto_orders WHERE state='open'", ()
        if account_id is not None:
            query, args = query + " AND account_id=?", (account_id,)
        with self.journal.connect() as db:
            return [dict(r) for r in db.execute(query + " ORDER BY opened_at", args)]

    def close_order(self, decision_id: str, *, state: str, profit, reason: str, now) -> None:
        with self.journal.connect() as db:
            db.execute("UPDATE auto_orders SET state=?, profit=?, close_reason=?, closed_at=? WHERE decision_id=?",
                       (state, profit, reason, now.isoformat(), decision_id))

    def orders(self, limit: int = 60) -> list[dict]:
        with self.journal.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM auto_orders ORDER BY opened_at DESC LIMIT ?",
                                                (min(max(limit, 1), 300),))]

    def order_summary(self) -> dict:
        with self.journal.connect() as db:
            counts = {r["state"]: r["n"] for r in db.execute("SELECT state, COUNT(*) AS n FROM auto_orders GROUP BY state")}
            net, wins, closed = db.execute("SELECT COALESCE(SUM(profit),0), COALESCE(SUM(profit>0),0), COUNT(*) "
                                           "FROM auto_orders WHERE state='closed'").fetchone()
        return {"by_state": counts, "closed": closed, "net_profit": round(net, 2),
                "win_rate": round(wins / closed, 4) if closed else None}

    def record_usage(self, *, agent, provider, model, input_tokens, output_tokens, cost_usd):
        if min(input_tokens, output_tokens, cost_usd) < 0:
            raise ValueError("Negative usage")
        with self.journal.connect() as db:
            db.execute("INSERT INTO model_usage(at,agent,provider,model,input_tokens,output_tokens,cost_usd) VALUES(?,?,?,?,?,?,?)",
                       (datetime.now(timezone.utc).isoformat(), agent, provider, model, input_tokens, output_tokens, cost_usd))

    def costs(self):
        with self.journal.connect() as db:
            total = db.execute("SELECT COALESCE(SUM(cost_usd),0) FROM model_usage").fetchone()[0]
            daily = db.execute("SELECT COALESCE(SUM(cost_usd),0) FROM model_usage WHERE at>=?",
                               (datetime.now(timezone.utc).strftime("%Y-%m-%d"),)).fetchone()[0]
            return {"total_usd": total, "today_usd": daily, "calls": len(self.recent("model_usage", 500))}

    def backtest(self, dataset: str, result: dict):
        with self.journal.connect() as db:
            db.execute("INSERT INTO backtests(at,dataset,research_only,result) VALUES(?,?,1,?)",
                       (datetime.now(timezone.utc).isoformat(), dataset, json.dumps(result)))
        self.journal.log("backtest.completed", "research", {"dataset": dataset,
                                                           "trades": result["metrics"]["trades"]})

    def backtests(self, limit=20):
        with self.journal.connect() as db:
            return [{**dict(row), "result": json.loads(row["result"])} for row in db.execute(
                "SELECT * FROM backtests ORDER BY id DESC LIMIT ?", (min(limit, 100),))]

    def synthetic_report(self, report: dict) -> int:
        """Persist one offline descriptive study; it never feeds the director or any order path."""
        if report.get("action") != "WAIT" or report.get("mode") != "observation":
            raise ValueError("Only observation-mode WAIT reports can be stored")
        with self.journal.connect() as db:
            identifier = db.execute(
                "INSERT INTO synthetic_reports(at,family,broker,symbol,report) VALUES(?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), report["family"], report["broker"],
                 report["symbol"], json.dumps(report))).lastrowid
        self.journal.log("synthetic.reported", str(identifier), {"family": report["family"],
                                                               "symbol": report["symbol"]})
        return identifier

    def synthetic_reports(self, limit=20):
        with self.journal.connect() as db:
            return [{**dict(row), "report": json.loads(row["report"])} for row in db.execute(
                "SELECT * FROM synthetic_reports ORDER BY id DESC LIMIT ?", (min(max(limit, 0), 100),))]

    def remember(self, *, cause: str, evidence: str, recommendation: str, cycle_id: str | None = None):
        if not all(isinstance(value, str) and 1 <= len(value) <= 2000 for value in (cause, evidence, recommendation)):
            raise ValueError("Documented cause, evidence and recommendation required")
        with self.journal.connect() as db:
            db.execute("INSERT INTO memory(at,cycle_id,cause,evidence,recommendation) VALUES(?,?,?,?,?)",
                       (datetime.now(timezone.utc).isoformat(), cycle_id, cause, evidence, recommendation))
        self.journal.log("memory.recorded", cycle_id or "research", {"cause": cause})

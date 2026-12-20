"""
V14.7 PostgreSQL persistence layer.
PostgreSQL is the primary audit store; CSV remains the paper-trading backup.
No order-placement functionality exists here.
"""
from __future__ import annotations
import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None

SCHEMA = r"""
CREATE TABLE IF NOT EXISTS trading_sessions (
    session_id TEXT PRIMARY KEY,
    trade_date DATE NOT NULL,
    symbol TEXT NOT NULL,
    mode TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS strategy_config (
    session_id TEXT PRIMARY KEY REFERENCES trading_sessions(session_id) ON DELETE CASCADE,
    config JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS signals (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT REFERENCES trading_sessions(session_id) ON DELETE SET NULL,
    signal_time TIMESTAMPTZ NOT NULL,
    nifty_ltp DOUBLE PRECISION,
    bias TEXT,
    technical_bias TEXT,
    pcr DOUBLE PRECISION,
    volume_status TEXT,
    confidence TEXT,
    quality TEXT,
    consistency TEXT,
    support DOUBLE PRECISION,
    resistance DOUBLE PRECISION,
    report JSONB
);
CREATE INDEX IF NOT EXISTS idx_signals_session_time ON signals(session_id, signal_time);
CREATE TABLE IF NOT EXISTS trades (
    trade_id TEXT PRIMARY KEY,
    session_id TEXT REFERENCES trading_sessions(session_id) ON DELETE SET NULL,
    symbol TEXT NOT NULL,
    option_type TEXT,
    strike DOUBLE PRECISION,
    expiry DATE,
    option_symbol TEXT,
    entry_time TIMESTAMPTZ,
    entry_price DOUBLE PRECISION,
    lot_size INTEGER,
    initial_sl DOUBLE PRECISION,
    initial_sl_points DOUBLE PRECISION,
    target DOUBLE PRECISION,
    target_points DOUBLE PRECISION,
    risk_reward DOUBLE PRECISION,
    support DOUBLE PRECISION,
    resistance DOUBLE PRECISION,
    exit_time TIMESTAMPTZ,
    exit_price DOUBLE PRECISION,
    pnl_points DOUBLE PRECISION,
    pnl_amount DOUBLE PRECISION,
    exit_reason TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN',
    entry_report JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS trade_events (
    id BIGSERIAL PRIMARY KEY,
    trade_id TEXT REFERENCES trades(trade_id) ON DELETE CASCADE,
    event_time TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    event_type TEXT NOT NULL,
    ltp DOUBLE PRECISION,
    old_sl DOUBLE PRECISION,
    new_sl DOUBLE PRECISION,
    support DOUBLE PRECISION,
    resistance DOUBLE PRECISION,
    reason TEXT,
    payload JSONB
);
CREATE INDEX IF NOT EXISTS idx_trade_events_trade_time ON trade_events(trade_id, event_time);
CREATE TABLE IF NOT EXISTS market_snapshots (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT REFERENCES trading_sessions(session_id) ON DELETE SET NULL,
    snapshot_time TIMESTAMPTZ NOT NULL,
    nifty_ltp DOUBLE PRECISION,
    support DOUBLE PRECISION,
    resistance DOUBLE PRECISION,
    bias TEXT,
    pcr DOUBLE PRECISION,
    payload JSONB
);
CREATE INDEX IF NOT EXISTS idx_market_snapshots_session_time ON market_snapshots(session_id, snapshot_time);
CREATE TABLE IF NOT EXISTS daily_summaries (
    trade_date DATE PRIMARY KEY,
    session_id TEXT REFERENCES trading_sessions(session_id) ON DELETE SET NULL,
    total_trades INTEGER NOT NULL DEFAULT 0,
    winners INTEGER NOT NULL DEFAULT 0,
    losers INTEGER NOT NULL DEFAULT 0,
    gross_profit DOUBLE PRECISION NOT NULL DEFAULT 0,
    gross_loss DOUBLE PRECISION NOT NULL DEFAULT 0,
    net_pnl DOUBLE PRECISION NOT NULL DEFAULT 0,
    win_rate DOUBLE PRECISION NOT NULL DEFAULT 0,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    details JSONB
);
"""

def _num(v):
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None

class PostgresDB:
    def __init__(self, dsn: Optional[str] = None, enabled: bool = True):
        self.dsn = dsn or os.getenv("NIFTY_POSTGRES_DSN") or os.getenv("DATABASE_URL")
        self.enabled = bool(enabled and self.dsn and psycopg)
        self._conn = None
        self.last_error = None
        self.schema_ok = False
        if self.enabled:
            try:
                self._connect()
                self.schema_ok = bool(self.ensure_schema())
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.enabled = False

    @classmethod
    def from_config(cls, config_path: Optional[Path] = None):
        cfg = {}
        if config_path and Path(config_path).exists():
            try:
                cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
        db = cfg.get("postgres", {})
        dsn_env = db.get("dsn_env", "NIFTY_POSTGRES_DSN")
        dsn = os.getenv(dsn_env) or os.getenv("DATABASE_URL") or db.get("dsn")
        enabled = bool(db.get("enabled", True))
        return cls(dsn=dsn, enabled=enabled)

    def _connect(self):
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self.dsn, row_factory=dict_row)
        return self._conn

    def ensure_schema(self):
        if not self.enabled:
            return False
        try:
            with self._connect().cursor() as cur:
                cur.execute(SCHEMA)
            self._conn.commit()
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            try: self._conn.rollback()
            except Exception: pass
            return False

    def _exec(self, sql, params=()):
        if not self.enabled:
            return False
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, params)
            self._conn.commit()
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            try: self._conn.rollback()
            except Exception: pass
            return False

    def start_session(self, session_id, trade_date, symbol, mode, config):
        ok = self._exec(
            """INSERT INTO trading_sessions(session_id,trade_date,symbol,mode,started_at)
               VALUES(%s,%s,%s,%s,NOW())
               ON CONFLICT(session_id) DO UPDATE SET status='OPEN'""",
            (session_id, trade_date, symbol, mode),
        )
        self._exec(
            """INSERT INTO strategy_config(session_id,config) VALUES(%s,%s::jsonb)
               ON CONFLICT(session_id) DO UPDATE SET config=EXCLUDED.config""",
            (session_id, json.dumps(config, default=str)),
        )
        return ok

    def end_session(self, session_id):
        return self._exec(
            "UPDATE trading_sessions SET ended_at=NOW(),status='CLOSED' WHERE session_id=%s",
            (session_id,),
        )

    def record_signal(self, session_id, report, nifty_ltp=None, support=None, resistance=None):
        if not self.enabled:
            return False
        return self._exec(
            """INSERT INTO signals(session_id,signal_time,nifty_ltp,bias,technical_bias,pcr,
               volume_status,confidence,quality,consistency,support,resistance,report)
               VALUES(%s,NOW(),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
            (session_id, _num(nifty_ltp), report.get("aggregated_bias"),
             report.get("technical_bias"), _num(report.get("pcr")),
             report.get("volume_status"), report.get("confidence"),
             report.get("signal_quality"), report.get("bias_consistency"),
             _num(support), _num(resistance), json.dumps(report, default=str)),
        )

    def record_snapshot(self, session_id, nifty_ltp, support, resistance, bias=None, pcr=None, payload=None):
        return self._exec(
            """INSERT INTO market_snapshots(session_id,snapshot_time,nifty_ltp,support,resistance,bias,pcr,payload)
               VALUES(%s,NOW(),%s,%s,%s,%s,%s,%s::jsonb)""",
            (session_id, _num(nifty_ltp), _num(support), _num(resistance),
             bias, _num(pcr), json.dumps(payload or {}, default=str)),
        )

    def record_trade_open(self, data):
        return self._exec(
            """INSERT INTO trades(trade_id,session_id,symbol,option_type,strike,expiry,option_symbol,
               entry_time,entry_price,lot_size,initial_sl,initial_sl_points,target,target_points,risk_reward,
               support,resistance,entry_report)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
               ON CONFLICT(trade_id) DO UPDATE SET entry_price=EXCLUDED.entry_price,
               initial_sl=EXCLUDED.initial_sl,target=EXCLUDED.target,status='OPEN'""",
            (data["trade_id"], data["session_id"], data["symbol"], data.get("option_type"),
             _num(data.get("strike")), data.get("expiry"), data.get("option_symbol"),
             data.get("entry_time"), _num(data.get("entry_price")), int(data.get("lot_size",1)),
             _num(data.get("initial_sl")), _num(data.get("initial_sl_points")),
             _num(data.get("target")), _num(data.get("target_points")),
             _num(data.get("risk_reward")), _num(data.get("support")), _num(data.get("resistance")),
             json.dumps(data.get("report",{}), default=str)),
        )

    def record_event(self, trade_id, event_type, ltp=None, old_sl=None, new_sl=None,
                     support=None, resistance=None, reason=None, payload=None):
        return self._exec(
            """INSERT INTO trade_events(trade_id,event_type,ltp,old_sl,new_sl,support,resistance,reason,payload)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
            (trade_id,event_type,_num(ltp),_num(old_sl),_num(new_sl),
             _num(support),_num(resistance),reason,json.dumps(payload or {},default=str)),
        )

    def record_trade_close(self, data):
        return self._exec(
            """UPDATE trades SET exit_time=%s,exit_price=%s,pnl_points=%s,pnl_amount=%s,
               exit_reason=%s,status='CLOSED' WHERE trade_id=%s""",
            (data.get("exit_time"), _num(data.get("exit_price")), _num(data.get("pnl_points")),
             _num(data.get("pnl_amount")), data.get("exit_reason"), data["trade_id"]),
        )

    def record_daily_summary(self, data):
        return self._exec(
            """INSERT INTO daily_summaries(trade_date,session_id,total_trades,winners,losers,
               gross_profit,gross_loss,net_pnl,win_rate,details)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
               ON CONFLICT(trade_date) DO UPDATE SET total_trades=EXCLUDED.total_trades,
               winners=EXCLUDED.winners,losers=EXCLUDED.losers,gross_profit=EXCLUDED.gross_profit,
               gross_loss=EXCLUDED.gross_loss,net_pnl=EXCLUDED.net_pnl,win_rate=EXCLUDED.win_rate,
               details=EXCLUDED.details""",
            (data["trade_date"],data.get("session_id"),int(data.get("total_trades",0)),
             int(data.get("winners",0)),int(data.get("losers",0)),_num(data.get("gross_profit")) or 0,
             _num(data.get("gross_loss")) or 0,_num(data.get("net_pnl")) or 0,
             _num(data.get("win_rate")) or 0,json.dumps(data.get("details",{}),default=str)),
        )

    def close(self):
        if self._conn and not self._conn.closed:
            self._conn.close()

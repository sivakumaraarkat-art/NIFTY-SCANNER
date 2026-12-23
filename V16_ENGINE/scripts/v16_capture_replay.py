"""Exact V16 session replay from the engine's own market capture (logs/replay/*.jsonl).

The text-log replay (backtest_production_replay) sees one NIFTY price every 30 seconds.
The live engine samples NIFTY every 2 seconds, and its spike / overextension state depends
on those samples, so the log replay can take trades that live blocked. This replay feeds
the real PaperTradeManager the recorded samples, quotes and Stage 9 reports in the order
the live engine received them. No broker, network, credentials or Telegram are used.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import socket
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

import backtest_production_replay as bpr
import nifty_contract_selector as selector

engine = bpr.engine
SPOT = "NSE:NIFTY 50"
MAX_QUOTE_AGE_SECONDS = 15      # options are captured about every 4 seconds
KINDS = {"quotes", "option_sample", "spot_sample", "stage9_input", "stage9_complete",
         "instrument_cache"}


def find_captures(folder: Path, day: str) -> list[Path]:
    """Capture files of one IST day (YYYYMMDD); more than one means the engine restarted."""
    out = []
    for path in sorted(Path(folder).glob("20*T*_*.jsonl")):
        with path.open(encoding="utf-8") as fh:
            try:
                first = json.loads(fh.readline())
            except ValueError:
                continue
        if _ist(first["received_at"]).strftime("%Y%m%d") == day:
            out.append(path)
    return out


def _ist(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp).astimezone(engine.IST)


def load_events(paths: list[Path]) -> tuple[list[dict], dict]:
    """Return the replay events in live order and a capture-quality summary."""
    events, dropped, samples, ended, handling = [], 0, 0, True, None
    for path in paths:
        ended = False
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:          # half-written last line after a crash
                    continue
                dropped = max(dropped, e.get("dropped", 0) + e.get("writer_errors", 0))
                kind = e["kind"]
                ended = ended or kind == "session_end"
                if kind not in KINDS:
                    continue
                e["at"] = _ist(e["received_at"])
                samples += kind == "spot_sample"
                if kind == "stage9_complete":
                    # The spot that handle_report used is stored in its completed report.
                    if handling is not None:
                        handling["spot_used"] = e["report"].get("current_price")
                    handling = None
                    continue
                if kind == "stage9_input":
                    handling = e
                    e["quotes_used"] = []
                elif kind == "quotes" and handling is not None and e.get("source") == "MainThread":
                    # Fetched by handle_report itself, e.g. the live entry price.
                    handling["quotes_used"].append(e["quotes"])
                events.append(e)
    return events, dict(files=len(paths), dropped=dropped, spot_samples=samples, ended=ended)


class CaptureBroker:
    """Last recorded price of each symbol; never a price from the future or a stale one."""

    def __init__(self, clock):
        self.clock, self.prices = clock, {}

    def update(self, symbol, price, at):
        if price is not None:
            self.prices[symbol] = (float(price), at)

    def ltp(self, symbols):
        if isinstance(symbols, str):
            symbols = [symbols]
        now = self.clock.now(engine.IST)
        out = {}
        for s in symbols:
            price, at = self.prices.get(s, (None, None))
            if price is not None and (now - at).total_seconds() <= MAX_QUOTE_AGE_SECONDS:
                out[s] = {"last_price": price}
        return out


def overextended_expiry(paper, minutes: float):
    """Replay-only candidate: the overextended block ignores a spike extreme older than `minutes`.

    Live keeps measuring from the first spike extreme until NIFTY retraces past it, which in a
    one-way move can block entries for hours. Returns replacements for two methods of `paper`.
    """
    original_sample, original_select = paper.sample_spike_fast, paper._v148_select_entry_mode
    seen = {"extreme": None, "at": None}

    def sample(price, now=None, **kw):
        result = original_sample(price, now, **kw)
        if paper.pre_spike_extreme_price != seen["extreme"]:
            seen.update(extreme=paper.pre_spike_extreme_price, at=now)
        return result

    def select(report, bias, nifty_ltp, spike_gate):
        result = original_select(report, bias, nifty_ltp, spike_gate)
        extreme = paper.pre_spike_extreme_price
        if result[0] != "BLOCKED" or extreme is None or seen["at"] is None:
            return result
        age = (engine.datetime.now(engine.IST) - seen["at"]).total_seconds() / 60
        if age < minutes:
            return result
        paper.pre_spike_extreme_price = None    # the breakout-extension limit still applies
        try:
            return original_select(report, bias, nifty_ltp, spike_gate)
        finally:
            paper.pre_spike_extreme_price = extreme
    return {"sample_spike_fast": sample, "_v148_select_entry_mode": select}


def replay_events(events: list[dict], output: Path, rules_version="v16", config_path=None,
                  overextended_minutes=None) -> dict:
    """Run one session through the real engine; returns trades, decisions and the engine log."""
    if not events:
        raise ValueError("empty capture")
    output.mkdir(parents=True, exist_ok=False)
    clock = bpr.ReplayClock
    clock.value = events[0]["at"]
    broker = CaptureBroker(clock)
    cache = {}
    for e in events:                        # the day's contract list, not market data
        if e["kind"] == "instrument_cache":
            cache.update({(c["expiry"], int(c["strike"]), c["kind"]): c["symbol"]
                          for c in e["contracts"]})
    trades, buffer = [], io.StringIO()
    with ExitStack() as stack, redirect_stdout(buffer):
        for target, name, value in (
                (engine, "datetime", clock), (selector, "datetime", clock),
                (engine, "NFO_INSTRUMENT_CACHE", cache), (engine, "NFO_CACHE_LOADED", True),
                (engine, "create_kite_client", bpr.forbid_network),
                (engine, "load_credentials", bpr.forbid_network),
                (engine, "get_telegram_gui", bpr.forbid_network),
                (socket.socket, "connect", bpr.forbid_network),
                (requests.sessions.Session, "request", bpr.forbid_network),
                (engine, "time", SimpleNamespace(sleep=lambda _: None))):
            stack.enter_context(patch.object(target, name, value))
        args = engine.apply_runtime_config(engine.build_arg_parser().parse_args(
            ["--config-path", str(config_path or bpr.ROOT / "production_config.json")]))
        paper = bpr.production_factory(args, output / "engine_events.csv", bpr.RecordingTelegram())
        paper.rules_version = engine.v16_rules.normalize_version(rules_version)
        if overextended_minutes is not None:
            for name, method in overextended_expiry(paper, overextended_minutes).items():
                stack.enter_context(patch.object(paper, name, method))
        original_close = paper.close_active_position

        def close(price, reason, report=None):
            record = dict(id=paper.current_trade_id, entry_time=paper.entry_time,
                          exit_time=paper._now(), mode=paper.entry_mode, strike=paper.option_strike,
                          kind=paper.option_type, expiry=str(paper.option_expiry_date),
                          entry=paper.entry_price, exit=price, reason=reason)
            result = original_close(price, reason, report)
            if result is not None:
                trades.append(record)
            return result
        stack.enter_context(patch.object(paper, "close_active_position", close))

        for e in events:
            kind, at = e["kind"], e["at"]
            if kind == "quotes":
                for symbol, row in e["quotes"].items():
                    broker.update(symbol, row.get("last_price"), at)
            elif kind == "option_sample":
                for symbol, price in e["quotes"].items():
                    broker.update(symbol, price, at)
            elif kind == "spot_sample":
                now = clock.value = datetime.fromisoformat(e["sampled_at"]).astimezone(engine.IST)
                if engine.is_force_exit_time_reached(now):
                    if paper.position:
                        paper.market_close_position(broker, reason="MARKET_CUTOFF")
                    continue
                broker.update(SPOT, e["price"], now)
                # Same order as the live fast_monitor_loop.
                paper.monitor_open_position_fast(broker, now)
                if e["price"] is not None and engine.is_spike_monitoring_allowed(now):
                    paper._v11_update_nifty_structure(e["price"], now)
                    paper._v14_publish_structure_update(e["price"])
                    paper.sample_spike_fast(e["price"], now, kite_client=broker,
                                            report=paper.last_report_snapshot)
            elif kind == "stage9_input":
                clock.value = at
                for quotes in e["quotes_used"]:
                    for symbol, row in quotes.items():
                        broker.update(symbol, row.get("last_price"), at)
                broker.update(SPOT, e.get("spot_used"), at)
                paper.handle_report(copy.deepcopy(e["report"]), kite_client=broker,
                                    stage8_output=e["stage8_lines"])
        unresolved = paper.current_trade_id if paper.position else None
    log = buffer.getvalue()
    (output / "runtime.log").write_text(log, encoding="utf-8")
    if any(m in log for m in ("Fast monitor error:", "S/R UPDATE WARNING", "Traceback")):
        raise RuntimeError(f"capture replay hit an engine error: {output}")
    return dict(trades=trades, unresolved=unresolved, log=log)


def live_trades(csv_path: Path) -> list[dict] | None:
    """Trades the live engine closed, from its own event CSV; None when there is no file."""
    if not Path(csv_path).exists():
        return None
    with Path(csv_path).open(encoding="utf-8", newline="") as fh:
        return [dict(entry_time=r["entry_time"], exit_time=r["exit_time"], strike=int(float(r["strike"])),
                     kind=r["option_type"], entry=float(r["option_entry_ltp"]),
                     exit=float(r["option_exit_ltp"]), reason=r["reason"])
                for r in csv.DictReader(fh)
                if r["event"].strip().upper() == "CLOSE"]


def mismatch(live: list[dict], replayed: list[dict], seconds=60) -> str | None:
    """None when the replay took the live trades, else a short reason."""
    if len(live) != len(replayed):
        return f"live took {len(live)} trade(s), the replay took {len(replayed)}"
    for a, b in zip(live, replayed):
        gap = abs((_naive(a["entry_time"]) - _naive(b["entry_time"])).total_seconds())
        if (int(a["strike"]), a["kind"]) != (int(b["strike"]), b["kind"]) or gap > seconds:
            return (f"live {a['strike']}{a['kind']} at {str(a['entry_time'])[11:16]}, replay "
                    f"{b['strike']}{b['kind']} at {str(b['entry_time'])[11:16]}")
    return None


def _naive(stamp) -> datetime:
    return datetime.fromisoformat(str(stamp)).replace(tzinfo=None)

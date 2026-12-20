#!/usr/bin/env python3
"""
NIFTY V14.9 Historical Log Replay & Backtesting Engine
Replays exact raw Stage 8/9 log snapshots from Oracle Cloud VM trading days,
re-evaluates all fixed gates, risk parameters, and trailing stops,
and produces comprehensive backtest performance analytics.
"""

import sys
import re
import math
from pathlib import Path
from datetime import datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Import core fixed strategy modules
from index_oi_scanner_stage8 import (
    calculate_option_structure,
    calculate_stage8_market_bias,
    calculate_technical_analysis,
)
from NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT import (
    PaperTradeManager,
    normalize_bias,
    normalize_label,
    parse_float,
    evaluate_pcr_support,
)


class MockTelegramGUI:
    def __init__(self):
        self.events = []
    def paper_entry(self, data):
        self.events.append(("ENTRY", data))
    def trade_exit(self, data):
        self.events.append(("EXIT", data))
    def trailing_sl_update(self, data):
        self.events.append(("TRAILING", data))
    def pre_spike(self, data):
        pass
    def breakout_watch(self, data):
        pass
    def breakout_confirmed(self, data):
        pass
    def send_notification(self, text, parse_mode="HTML"):
        pass
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def parse_cycles_from_log(log_path):
    """Parse complete 30-second cycles from raw stage10 output log."""
    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    # Split by Stage 8 header
    cycle_blocks = re.split(r"NIFTY STAGE 8 OI \+ TECHNICAL \+ MARKET BIAS SCANNER", text)
    cycles = []

    for block in cycle_blocks:
        if "INDEX       :" not in block or "OPTION OI / PRICE ACTION" not in block:
            continue

        # Extract timestamp
        ts_match = re.search(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]", block)
        if not ts_match:
            continue
        timestamp_str = ts_match.group(1)

        # Extract Spot Index
        spot_match = re.search(r"INDEX\s*:\s*([\d\.]+)", block)
        if not spot_match:
            continue
        spot_ltp = float(spot_match.group(1))

        # Extract Option Chain rows
        chain = []
        chain_section_match = re.search(r"TYPE\s+STRIKE\s+LTP\s+dLTP\s+OI\s+dOI\s+VOLUME ACTIVITY\s*\n-+([\s\S]*?)={50,}", block)
        if chain_section_match:
            for line in chain_section_match.group(1).strip().splitlines():
                parts = line.split()
                if len(parts) >= 7 and parts[0] in ("CE", "PE"):
                    try:
                        opt_type = parts[0]
                        strike = float(parts[1])
                        ltp = float(parts[2])
                        dltp = float(parts[3])
                        oi = int(parts[4].replace(",", ""))
                        doi = int(parts[5].replace(",", ""))
                        vol = int(parts[6].replace(",", ""))
                        chain.append({
                            "type": opt_type,
                            "strike": strike,
                            "ltp": ltp,
                            "dltp": dltp,
                            "oi": oi,
                            "doi": doi,
                            "volume": vol,
                        })
                    except (ValueError, IndexError):
                        continue

        # Extract Technical values
        vwap_match = re.search(r"VWAP\s*:\s*([\d\.]+)", block)
        ema9_match = re.search(r"EMA 9\s*:\s*([\d\.]+)", block)
        ema20_match = re.search(r"EMA 20\s*:\s*([\d\.]+)", block)
        vol_stat_match = re.search(r"VOLUME STATUS\s*:\s*(\w+)", block)
        vol_ratio_match = re.search(r"VOLUME RATIO\s*:\s*([\d\.]+)", block)
        pcr_match = re.search(r"TOTAL PCR\s*:\s*([\d\.]+)", block) or re.search(r"PCR\s*:\s*([\d\.]+)", block)
        tech_bias_match = re.search(r"TECHNICAL BIAS\s*:\s*([A-Za-z_]+)", block)

        vwap = float(vwap_match.group(1)) if vwap_match else None
        ema9 = float(ema9_match.group(1)) if ema9_match else None
        ema20 = float(ema20_match.group(1)) if ema20_match else None
        vol_stat = vol_stat_match.group(1) if vol_stat_match else "NORMAL"
        vol_ratio = float(vol_ratio_match.group(1)) if vol_ratio_match else 1.0
        pcr = float(pcr_match.group(1)) if pcr_match else 1.0
        raw_tech_bias = tech_bias_match.group(1) if tech_bias_match else "NEUTRAL"

        # Calculate Call & Put OI Changes
        call_doi_sum = sum(row["doi"] for row in chain if row["type"] == "CE")
        put_doi_sum = sum(row["doi"] for row in chain if row["type"] == "PE")

        cycles.append({
            "timestamp": timestamp_str,
            "spot_ltp": spot_ltp,
            "chain": chain,
            "vwap": vwap,
            "ema9": ema9,
            "ema20": ema20,
            "vol_stat": vol_stat,
            "vol_ratio": vol_ratio,
            "pcr": pcr,
            "raw_tech_bias": raw_tech_bias,
            "call_doi_sum": call_doi_sum,
            "put_doi_sum": put_doi_sum,
        })

    return cycles


def run_backtest_on_log(log_path, output_title="Backtest"):
    print(f"\n{'='*80}")
    print(f"RUNNING V14.9 BACKTEST REPLAY: {output_title}")
    print(f"Log source: {log_path}")
    print(f"{'='*80}")

    cycles = parse_cycles_from_log(log_path)
    print(f"Successfully extracted {len(cycles)} market cycle snapshots.")

    if not cycles:
        print("No valid cycles found in log.")
        return []

    # Initialize Engine with temporary dummy file
    import tempfile
    temp_dir = tempfile.TemporaryDirectory()
    csv_path = Path(temp_dir.name) / "backtest_trades.csv"

    telegram = MockTelegramGUI()
    engine = PaperTradeManager(
        instrument="NIFTY",
        lot_size=50,
        reference_price=None,
        sl_points=40,
        target_points=None,
        csv_path=csv_path,
        telegram_gui=telegram,
    )

    # Window of Stage 8 reports for Stage 9 aggregation
    stage8_window = []
    window_size = 3
    threshold = 2

    closed_trades = []

    for i, cyc in enumerate(cycles):
        dt = datetime.strptime(cyc["timestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
        spot_ltp = cyc["spot_ltp"]
        chain = cyc["chain"]

        # Synchronize engine virtual clock with simulation cycle
        engine._now = lambda: cyc["timestamp"]

        # 1. Evaluate Stage 8 Technical Bias with fixed hierarchy
        vwap_status = "UNKNOWN"
        if cyc["vwap"]:
            vwap_status = "ABOVE" if spot_ltp > cyc["vwap"] else "BELOW"

        ema_status = "UNKNOWN"
        if cyc["ema9"] and cyc["ema20"]:
            ema_status = "BULLISH" if cyc["ema9"] > cyc["ema20"] else "BEARISH"

        bullish_points = (1 if vwap_status == "ABOVE" else 0) + (1 if ema_status == "BULLISH" else 0)
        bearish_points = (1 if vwap_status == "BELOW" else 0) + (1 if ema_status == "BEARISH" else 0)

        tech_bias = "NEUTRAL"
        if cyc["raw_tech_bias"] in ("BULL_TRAP_CONFIRMED", "CAUTION_BULL_TRAP"):
            tech_bias = "CAUTION_BULL_TRAP"
        elif cyc["raw_tech_bias"] in ("BEAR_TRAP_CONFIRMED", "CAUTION_BEAR_TRAP"):
            tech_bias = "CAUTION_BEAR_TRAP"
        elif bearish_points >= 2:
            tech_bias = "BEARISH"
        elif bullish_points >= 2:
            tech_bias = "BULLISH"

        technical_dict = {
            "technical_bias": tech_bias,
            "volume_status": cyc["vol_stat"],
            "volume_ratio": cyc["vol_ratio"],
            "vwap_status": vwap_status,
            "ema_status": ema_status,
        }

        # 2. Evaluate Fixed Option Structure Scoring
        opt_struct = calculate_option_structure(cyc["call_doi_sum"], cyc["put_doi_sum"], cyc["pcr"])

        # 3. Evaluate Stage 8 Market Bias
        s8_bias = calculate_stage8_market_bias(technical_dict, opt_struct, cyc["pcr"])

        # Feed Stage 8 to Stage 9 Observation Window
        stage8_window.append({
            "market_bias": s8_bias["market_bias"],
            "confidence": s8_bias["confidence"],
            "signal_quality": s8_bias["signal_quality"],
            "volume_status": cyc["vol_stat"],
            "volume_ratio": cyc["vol_ratio"],
            "technical_bias": tech_bias,
            "pcr": cyc["pcr"],
            "spot_ltp": spot_ltp,
        })
        if len(stage8_window) > window_size:
            stage8_window.pop(0)

        # Stage 9 Multi-cycle Aggregation
        recent_biases = [x["market_bias"] for x in stage8_window]
        bullish_count = sum(1 for b in recent_biases if "BULLISH" in b)
        bearish_count = sum(1 for b in recent_biases if "BEARISH" in b)

        confirmed_bias = "NEUTRAL"
        bias_consistency = "CHOPPY"
        if bullish_count >= threshold:
            confirmed_bias = "BULLISH"
            bias_consistency = "CONFIRMED"
        elif bearish_count >= threshold:
            confirmed_bias = "BEARISH"
            bias_consistency = "CONFIRMED"

        # Fixed Stage 9 PCR Conflict Check
        pcr_bias = "BULLISH" if cyc["pcr"] > 1.10 else ("BEARISH" if cyc["pcr"] < 0.90 else "NEUTRAL")
        conflict = False
        if confirmed_bias == "BULLISH" and pcr_bias == "BEARISH":
            conflict = True
        elif confirmed_bias == "BEARISH" and pcr_bias == "BULLISH":
            conflict = True

        final_bias = f"{confirmed_bias} WITH CAUTION" if conflict and confirmed_bias != "NEUTRAL" else confirmed_bias

        stage9_report = {
            "aggregated_bias": confirmed_bias,
            "bias_consistency": bias_consistency,
            "final_bias": final_bias,
            "technical_bias": tech_bias,
            "confidence": s8_bias["confidence"],
            "signal_quality": s8_bias["signal_quality"],
            "volume_status": cyc["vol_stat"],
            "volume_ratio": cyc["vol_ratio"],
            "pcr": cyc["pcr"],
            "current_price": spot_ltp,
        }

        # Check Active Trade Management
        if engine.position == "LONG" and engine.option_type and engine.option_strike:
            # Find current LTP for active contract in chain
            opt_row = next((r for r in chain if r["type"] == engine.option_type and r["strike"] == engine.option_strike), None)
            if opt_row:
                current_opt_ltp = opt_row["ltp"]

                # Check EOD 15:25:00 IST Squareoff
                is_eod = (dt.time() >= time(15, 25, 0)) or (i == len(cycles) - 1)
                should_exit, reason = engine._v14_should_exit(current_opt_ltp, spot_ltp, stage9_report, now=dt)

                if not should_exit and is_eod:
                    should_exit = True
                    reason = "EOD_SQUAREOFF_1525" if dt.time() >= time(15, 25, 0) else "END_OF_SESSION"

                if should_exit:
                    entry_p = engine.entry_price
                    pnl_pts = current_opt_ltp - entry_p
                    pnl_amt = pnl_pts * engine.lot_size
                    duration_s = (dt - datetime.strptime(engine.entry_time, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)).total_seconds()

                    trade_info = {
                        "trade_id": engine.current_trade_id,
                        "type": engine.option_type,
                        "strike": engine.option_strike,
                        "entry_time": engine.entry_time,
                        "exit_time": cyc["timestamp"],
                        "entry_price": entry_p,
                        "exit_price": current_opt_ltp,
                        "peak_price": getattr(engine, "v14_peak_option", current_opt_ltp),
                        "trailing_sl": getattr(engine, "v14_trailing_sl", engine.stop_loss),
                        "pnl_points": pnl_pts,
                        "pnl_amount": pnl_amt,
                        "exit_reason": reason,
                        "duration_minutes": duration_s / 60.0,
                    }
                    closed_trades.append(trade_info)
                    engine.close_active_position(current_opt_ltp, reason, stage9_report)

        # Check New Entry
        if engine.position is None and dt.time() < time(15, 0, 0):
            # Select contract
            target_type = "PE" if confirmed_bias == "BEARISH" else ("CE" if confirmed_bias == "BULLISH" else None)
            if target_type:
                candidates = [r for r in chain if r["type"] == target_type and 100.0 <= r["ltp"] <= 150.0]
                candidates.sort(key=lambda x: x["oi"], reverse=True)
                if candidates:
                    chosen = candidates[0]
                    can_enter, reason = engine._v149_entry_allowed(now=dt)
                    if can_enter and not conflict and bias_consistency == "CONFIRMED" and s8_bias["confidence"] in ("HIGH", "STRONG"):
                        pcr_ok, _ = evaluate_pcr_support(confirmed_bias, cyc["pcr"])
                        if pcr_ok:
                            engine.open_position(
                                direction="LONG",
                                nifty_ltp=spot_ltp,
                                option_ltp=chosen["ltp"],
                                option_symbol=f"NIFTY_{int(chosen['strike'])}_{chosen['type']}",
                                strike=int(chosen["strike"]),
                                option_type=chosen["type"],
                                report=stage9_report,
                                entry_mode="NORMAL",
                                entry_reason="V14.9_CONFIRMED_TREND_ENTRY",
                            )

    temp_dir.cleanup()

    # Print Backtest Performance Summary
    print("\n" + "=" * 80)
    print(f"BACKTEST TRADES EXECUTION LOG ({output_title})")
    print("=" * 80)

    total_pnl_pts = 0.0
    total_pnl_amt = 0.0
    wins = 0
    losses = 0

    for idx, tr in enumerate(closed_trades, 1):
        total_pnl_pts += tr["pnl_points"]
        total_pnl_amt += tr["pnl_amount"]
        if tr["pnl_points"] > 0:
            wins += 1
            res_symbol = "🟢 WIN "
        else:
            losses += 1
            res_symbol = "🔴 LOSS"

        print(
            f"Trade #{idx:02d} | {res_symbol} | {tr['strike']} {tr['type']} | "
            f"ENTRY: {tr['entry_time']} @ ₹{tr['entry_price']:.2f} | "
            f"EXIT: {tr['exit_time']} @ ₹{tr['exit_price']:.2f} | "
            f"PEAK: ₹{tr['peak_price']:.2f} | "
            f"P&L: {tr['pnl_points']:+6.2f} pts ({tr['pnl_amount']:+8.2f} INR) | "
            f"DUR: {tr['duration_minutes']:4.1f}m | REASON: {tr['exit_reason']}"
        )

    print("\n" + "=" * 80)
    print(f"PERFORMANCE METRICS SUMMARY ({output_title})")
    print("=" * 80)
    total_trades = len(closed_trades)
    win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0

    print(f"Total Trades Taken   : {total_trades}")
    print(f"Winning Trades       : {wins}")
    print(f"Losing Trades        : {losses}")
    print(f"Win Rate             : {win_rate:.1f}%")
    print(f"Total Net Points     : {total_pnl_pts:+.2f} pts")
    print(f"Total Net P&L (1 Lot): ₹{total_pnl_amt:+.2f}")
    if wins > 0 and losses > 0:
        avg_win = sum(t["pnl_points"] for t in closed_trades if t["pnl_points"] > 0) / wins
        avg_loss = abs(sum(t["pnl_points"] for t in closed_trades if t["pnl_points"] < 0) / losses)
        profit_factor = (wins * avg_win) / (losses * avg_loss) if avg_loss > 0 else 0.0
        print(f"Average Win          : +{avg_win:.2f} pts")
        print(f"Average Loss         : -{avg_loss:.2f} pts")
        print(f"Profit Factor        : {profit_factor:.2f}")
    elif wins > 0:
        avg_win = sum(t["pnl_points"] for t in closed_trades if t["pnl_points"] > 0) / wins
        print(f"Average Win          : +{avg_win:.2f} pts")
        print(f"Profit Factor        : Infinite (100% Win Rate)")
    print("=" * 80)

    return closed_trades


if __name__ == "__main__":
    if len(sys.argv) > 1:
        log_files = sys.argv[1:]
    else:
        log_files = ["logs/stage10_output_20261008.log"]

    for lf in log_files:
        run_backtest_on_log(lf, Path(lf).stem)


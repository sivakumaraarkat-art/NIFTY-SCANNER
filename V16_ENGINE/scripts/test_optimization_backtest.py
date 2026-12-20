import sys
from pathlib import Path
from datetime import datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

sys.path.insert(0, str(Path(__file__).parent))
from backtest_replay_v149 import parse_cycles_from_log, calculate_option_structure, calculate_stage8_market_bias, MockTelegramGUI
from NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT import PaperTradeManager, evaluate_pcr_support

def run_bulletproof_backtest(log_path, output_title="Bulletproof"):
    cycles = parse_cycles_from_log(log_path)
    if not cycles:
        return

    telegram = MockTelegramGUI()
    import tempfile
    temp_dir = tempfile.TemporaryDirectory()
    csv_path = Path(temp_dir.name) / "test_trades.csv"

    engine = PaperTradeManager(
        instrument="NIFTY",
        lot_size=50,
        reference_price=None,
        sl_points=40,
        target_points=None,
        csv_path=csv_path,
        telegram_gui=telegram,
    )

    # Configure refined thresholds
    engine.exit_cooldown_seconds = 300  # 5 min smart cooldown
    engine.v14_profit_lock_points = 10.0 # Tier 1 trigger
    engine.v14_emergency_cap_points = 15.0 # Max emergency risk ceiling
    engine.v149_normal_max_risk_points = 12.0 # Bounded initial SL

    stage8_window = []
    closed_trades = []

    for i, cyc in enumerate(cycles):
        dt = datetime.strptime(cyc["timestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
        spot_ltp = cyc["spot_ltp"]
        chain = cyc["chain"]
        engine._now = lambda: cyc["timestamp"]

        # Morning VWAP proxy
        vwap_status = "UNKNOWN"
        if cyc["vwap"]:
            vwap_status = "ABOVE" if spot_ltp > cyc["vwap"] else "BELOW"

        ema_status = "UNKNOWN"
        if cyc["ema9"] and cyc["ema20"]:
            ema_status = "BULLISH" if cyc["ema9"] > cyc["ema20"] else "BEARISH"
        elif cyc["vwap"]:
            # Early morning proxy when EMA20 is still warming up
            ema_status = "BEARISH" if spot_ltp < cyc["vwap"] else "BULLISH"

        bearish_points = (1 if vwap_status == "BELOW" else 0) + (1 if ema_status == "BEARISH" else 0)
        bullish_points = (1 if vwap_status == "ABOVE" else 0) + (1 if ema_status == "BULLISH" else 0)

        tech_bias = "NEUTRAL"
        if cyc["raw_tech_bias"] in ("BULL_TRAP_CONFIRMED", "CAUTION_BULL_TRAP"):
            tech_bias = "CAUTION_BULL_TRAP"
        elif cyc["raw_tech_bias"] in ("BEAR_TRAP_CONFIRMED", "CAUTION_BEAR_TRAP"):
            tech_bias = "CAUTION_BEAR_TRAP"
        elif bearish_points >= 2:
            tech_bias = "BEARISH"
        elif bullish_points >= 2:
            tech_bias = "BULLISH"

        opt_struct = calculate_option_structure(cyc["call_doi_sum"], cyc["put_doi_sum"], cyc["pcr"])
        tech_dict = {
            "technical_bias": tech_bias,
            "volume_status": cyc["vol_stat"],
            "volume_ratio": cyc["vol_ratio"],
            "vwap_status": vwap_status,
            "ema_status": ema_status,
        }
        s8_bias = calculate_stage8_market_bias(tech_dict, opt_struct, cyc["pcr"])

        stage8_window.append({
            "market_bias": s8_bias["market_bias"],
            "confidence": s8_bias["confidence"],
            "signal_quality": s8_bias["signal_quality"],
            "technical_bias": tech_bias,
            "pcr": cyc["pcr"],
            "spot_ltp": spot_ltp,
        })
        if len(stage8_window) > 3:
            stage8_window.pop(0)

        recent_biases = [x["market_bias"] for x in stage8_window]
        bullish_count = sum(1 for b in recent_biases if "BULLISH" in b)
        bearish_count = sum(1 for b in recent_biases if "BEARISH" in b)

        confirmed_bias = "NEUTRAL"
        bias_consistency = "CHOPPY"
        if bullish_count >= 2:
            confirmed_bias = "BULLISH"
            bias_consistency = "CONFIRMED"
        elif bearish_count >= 2:
            confirmed_bias = "BEARISH"
            bias_consistency = "CONFIRMED"

        pcr_bias = "BULLISH" if cyc["pcr"] > 1.10 else ("BEARISH" if cyc["pcr"] < 0.90 else "NEUTRAL")
        conflict = (confirmed_bias == "BULLISH" and pcr_bias == "BEARISH") or (confirmed_bias == "BEARISH" and pcr_bias == "BULLISH")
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

        # Active Trade Management with Multi-Tier Profit Locking
        if engine.position == "LONG" and engine.option_type and engine.option_strike:
            opt_row = next((r for r in chain if r["type"] == engine.option_type and r["strike"] == engine.option_strike), None)
            if opt_row:
                current_opt_ltp = opt_row["ltp"]
                entry_p = float(engine.entry_price)
                peak_p = max(getattr(engine, "v14_peak_option", entry_p), current_opt_ltp)
                engine.v14_peak_option = peak_p
                peak_gain = peak_p - entry_p

                # Tier 1: +10.0 pts gain -> Lock +4.0 pts profit
                if peak_gain >= 10.0:
                    tier1_sl = entry_p + 4.0
                    engine.v14_trailing_sl = max(float(engine.v14_trailing_sl or 0.0), tier1_sl)

                # Tier 2: +18.0 pts gain -> Lock +10.0 pts profit
                if peak_gain >= 18.0:
                    tier2_sl = entry_p + 10.0
                    engine.v14_trailing_sl = max(float(engine.v14_trailing_sl or 0.0), tier2_sl)

                # Tier 3: +28.0 pts gain -> Dynamic Trailing with 10 pt distance
                if peak_gain >= 28.0:
                    engine.v14_trailing_active = True
                    trail_sl = peak_p - 10.0
                    engine.v14_trailing_sl = max(float(engine.v14_trailing_sl or 0.0), trail_sl)

                is_eod = (dt.time() >= time(15, 25, 0)) or (i == len(cycles) - 1)
                should_exit, reason = engine._v14_should_exit(current_opt_ltp, spot_ltp, stage9_report, now=dt)

                if not should_exit and is_eod:
                    should_exit = True
                    reason = "EOD_SQUAREOFF_1525"

                if should_exit:
                    pnl_pts = current_opt_ltp - entry_p
                    pnl_amt = pnl_pts * engine.lot_size
                    duration_s = (dt - datetime.strptime(engine.entry_time, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)).total_seconds()
                    closed_trades.append({
                        "trade_id": engine.current_trade_id,
                        "type": engine.option_type,
                        "strike": engine.option_strike,
                        "entry_time": engine.entry_time,
                        "exit_time": cyc["timestamp"],
                        "entry_price": entry_p,
                        "exit_price": current_opt_ltp,
                        "peak_price": peak_p,
                        "pnl_points": pnl_pts,
                        "pnl_amount": pnl_amt,
                        "exit_reason": reason,
                        "duration_minutes": duration_s / 60.0,
                    })
                    engine.close_active_position(current_opt_ltp, reason, stage9_report)

        # Anti-Chasing Filter: Do not enter if spot is > 65 pts away from VWAP (over-extended)
        is_extended = False
        if cyc["vwap"] is not None:
            dist_vwap = abs(spot_ltp - cyc["vwap"])
            if dist_vwap > 65.0:
                is_extended = True

        # Check New Entry
        if engine.position is None and time(9, 25, 0) <= dt.time() < time(15, 0, 0):
            target_type = "PE" if confirmed_bias == "BEARISH" else ("CE" if confirmed_bias == "BULLISH" else None)
            if target_type and not is_extended:
                candidates = [r for r in chain if r["type"] == target_type and 100.0 <= r["ltp"] <= 150.0]
                candidates.sort(key=lambda x: x["oi"], reverse=True)
                if candidates:
                    chosen = candidates[0]
                    can_enter, reason = engine._v149_entry_allowed(now=dt)
                    if can_enter and not conflict and bias_consistency == "CONFIRMED" and s8_bias["confidence"] in ("MEDIUM", "HIGH", "STRONG"):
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
                                entry_reason="BULLETPROOF_TREND_ENTRY",
                            )

    temp_dir.cleanup()

    print("\n" + "=" * 80)
    print(f"BULLETPROOF ENGINE BACKTEST RESULTS: {output_title}")
    print("=" * 80)
    total_pts = 0.0
    total_amt = 0.0
    wins = 0
    losses = 0

    for idx, tr in enumerate(closed_trades, 1):
        total_pts += tr["pnl_points"]
        total_amt += tr["pnl_amount"]
        if tr["pnl_points"] > 0:
            wins += 1
            res = "🟢 WIN "
        else:
            losses += 1
            res = "🔴 LOSS"
        print(f"Trade #{idx:02d} | {res} | {tr['strike']} {tr['type']} | ENTRY: {tr['entry_time']} @ ₹{tr['entry_price']:.2f} | EXIT: {tr['exit_time']} @ ₹{tr['exit_price']:.2f} | PEAK: ₹{tr['peak_price']:.2f} | P&L: {tr['pnl_points']:+6.2f} pts ({tr['pnl_amount']:+8.2f} INR) | DUR: {tr['duration_minutes']:4.1f}m | REASON: {tr['exit_reason']}")

    print("-" * 80)
    total_trades = len(closed_trades)
    win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
    print(f"Total Trades Taken   : {total_trades}")
    print(f"Win Rate             : {win_rate:.1f}% ({wins}W / {losses}L)")
    print(f"Total Net Points     : {total_pts:+.2f} pts")
    print(f"Total Net P&L (1 Lot): ₹{total_amt:+.2f}")
    if wins > 0 and losses > 0:
        avg_win = sum(t["pnl_points"] for t in closed_trades if t["pnl_points"] > 0) / wins
        avg_loss = abs(sum(t["pnl_points"] for t in closed_trades if t["pnl_points"] < 0) / losses)
        print(f"Average Win          : +{avg_win:.2f} pts | Average Loss: -{avg_loss:.2f} pts")
    elif wins > 0:
        avg_win = sum(t["pnl_points"] for t in closed_trades if t["pnl_points"] > 0) / wins
        print(f"Average Win          : +{avg_win:.2f} pts | Profit Factor: 100% Win Rate")
    print("=" * 80)

if __name__ == "__main__":
    for lf in sys.argv[1:]:
        run_bulletproof_backtest(lf, Path(lf).stem)


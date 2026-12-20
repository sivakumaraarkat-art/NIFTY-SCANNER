# Telegram is intentionally not handled here; notifications are centralized in telegram_gui.py.
#!/usr/bin/env python3
"""
Stage 9 wrapper: runs `index_oi_scanner_stage8.py` and produces a
multi-cycle confirmation / Market Information Report without modifying
Stage 8. The wrapper launches Stage 8 as a subprocess (unbuffered),
parses repeated "STAGE 8 - MARKET BIAS" blocks from stdout, keeps a
sliding window of recent biases and prints a Stage 9 informational
report.

Usage example:

python -u index_oi_scanner_stage9.py --refresh-seconds 30 --cycles 6 --window 3 --threshold 2

"""
import argparse
import json
import subprocess
import sys
from collections import deque, Counter
from datetime import datetime
from pathlib import Path

# Windows/VS Code console safety. Telegram formatting remains Unicode-capable
# in telegram_gui.py; this only prevents console encoding failures.
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

MARKER = "STAGE 8 - MARKET BIAS"


def terminate_child_process(proc, timeout=5):
    """Terminate Stage 8 cleanly, then force-kill if it does not exit."""
    if proc is None or proc.poll() is not None:
        return

    print("Terminating Stage 8 subprocess...")
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
        print("Stage 8 subprocess terminated cleanly.")
        return
    except subprocess.TimeoutExpired:
        print("Stage 8 did not terminate within timeout; killing subprocess...")
    except Exception as exc:
        print(f"Stage 8 terminate failed: {exc}")

    try:
        proc.kill()
        proc.wait(timeout=2)
        print("Stage 8 subprocess killed.")
    except Exception as exc:
        print(f"Stage 8 kill failed: {exc}")



def parse_stage8_block(lines):
    """Given a list of lines (the block after the marker), extract fields.
    Returns dict with keys: market_bias, confidence, signal_quality, bullish_points, bearish_points, pcr
    """
    data = {
        "market_bias": None,
        "confidence": None,
        "signal_quality": None,
        "bullish_points": None,
        "bearish_points": None,
        "pcr": None,
        "volume_ratio": None,
        "volume_status": None,
        "technical_bias": None,
    }

    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("REPORT_JSON:"):
            continue
        try:
            payload = json.loads(stripped.split(":", 1)[1].strip())
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(payload, dict):
            for key in data:
                if key in payload:
                    data[key] = payload[key]
            return data

    for ln in lines:
        ln = ln.strip()
        if ln.startswith("MARKET BIAS"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["market_bias"] = parts[1].strip()
        elif ln.startswith("CONFIDENCE"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["confidence"] = parts[1].strip()
        elif ln.startswith("SIGNAL QUALITY"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["signal_quality"] = parts[1].strip()
        elif ln.startswith("BULLISH POINTS"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["bullish_points"] = parts[1].strip()
        elif ln.startswith("BEARISH POINTS"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["bearish_points"] = parts[1].strip()
        elif ln.startswith("VOLUME RATIO"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["volume_ratio"] = parts[1].strip()
        elif ln.startswith("VOLUME STATUS"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["volume_status"] = parts[1].strip()
        elif ln.startswith("TECHNICAL BIAS"):
            parts = ln.split(":", 1)
            if len(parts) == 2:
                data["technical_bias"] = parts[1].strip()
        elif ln.startswith("PCR"):
            # line can be like: PCR                : 0.72
            parts = ln.split(":", 1)
            if len(parts) == 2:
                try:
                    data["pcr"] = float(parts[1].strip())
                except Exception:
                    data["pcr"] = None
    return data


def print_stage9_report(window_list, last_stage8, threshold, previous_state=None):
    """Produce a concise Stage 9 Market Information Report to stdout.

    Uses explicit `threshold` to determine confirmation. Neutral counts
    as lack of confirmation rather than a competing bias.
    Returns the computed aggregated bias string for state-change tracking.
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = len(window_list)
    counts = Counter(window_list)

    bullish = counts.get("BULLISH", 0)
    bearish = counts.get("BEARISH", 0)
    neutral = counts.get("NEUTRAL", 0)

    # Determine aggregated bias using explicit threshold and treating NEUTRAL as "no vote"
    confirmed_bias = None

    if bullish >= threshold and bullish > bearish:
        confirmed_bias = "BULLISH"
        confirm_count = bullish
    elif bearish >= threshold and bearish > bullish:
        confirmed_bias = "BEARISH"
        confirm_count = bearish
    else:
        confirmed_bias = "NEUTRAL"
        confirm_count = counts.get("NEUTRAL", 0)

    # Strength / consistency label
    if confirmed_bias in ("BULLISH", "BEARISH"):
        if confirm_count == total:
            bias_consistency = "STRONG"
        elif confirm_count >= threshold:
            bias_consistency = "CONFIRMED"
        else:
            bias_consistency = "WEAK"
    else:
        bias_consistency = "UNCONFIRMED"

    # Compose report
    print()
    print("=" * 80)
    print(f"STAGE 9 - MARKET INFORMATION REPORT    {now}")
    print("=" * 80)
    print(f"OBSERVATION WINDOW : {total} cycles")
    print(f"BIAS HISTORY       : {', '.join(window_list)}")
    print()
    print(f"BULLISH COUNT      : {bullish}/{total}")
    print(f"BEARISH COUNT      : {bearish}/{total}")
    print(f"NEUTRAL COUNT      : {neutral}/{total}")
    print()
    print(f"AGGREGATED BIAS    : {confirmed_bias}")
    print(f"BIAS CONSISTENCY   : {bias_consistency} ({confirm_count}/{total})")
    print(f"CONSISTENCY RULE   : {threshold}/{total} cycles required")
    print(f"SOURCE             : Stage 8 repeated observations")

    # Conflict detection using PCR and technical bias
    # Use same PCR thresholds as Stage 8: > 1.10 (bullish), < 0.90 (bearish), else neutral
    pcr_bias = None
    conflict = False
    if last_stage8 and last_stage8.get('pcr') is not None:
        pcr = last_stage8['pcr']
        if pcr > 1.10:
            pcr_bias = 'BULLISH'
        elif pcr < 0.90:
            pcr_bias = 'BEARISH'
        else:
            pcr_bias = 'NEUTRAL'
        # conflict when PCR actively contradicts aggregated bias (and aggregated not NEUTRAL)
        # SHORT-SQUEEZE / MOMENTUM OVERRIDE (Indian Market Dynamic):
        # In Indian markets, when Technical Bias is strongly BULLISH with NORMAL/HIGH volume,
        # low PCR (0.65-0.90) represents call-writer short-squeeze, NOT a bearish conflict.
        tech_b = str(last_stage8.get('technical_bias', '')).upper() if last_stage8 else ''
        vol_s = str(last_stage8.get('volume_status', '')).upper() if last_stage8 else ''
        if confirmed_bias == 'BULLISH' and pcr_bias == 'BEARISH':
            if tech_b == 'BULLISH' and vol_s in ('NORMAL', 'HIGH', 'STRONG') and pcr >= 0.60:
                conflict = False  # Short-squeeze momentum breakout; allow trade
            else:
                conflict = True
        elif confirmed_bias == 'BEARISH' and pcr_bias == 'BULLISH':
            if tech_b == 'BEARISH' and vol_s in ('NORMAL', 'HIGH', 'STRONG') and pcr <= 1.40:
                conflict = False  # Long-liquidation breakdown; allow trade
            else:
                conflict = True
    # also consider weak volume or volume climax as a cautionary signal
    if last_stage8 and last_stage8.get('volume_status') is not None:
        vol_stat = str(last_stage8.get('volume_status')).upper()
        if vol_stat in ('LOW', 'WEAK', 'CLIMAX') and confirmed_bias != 'NEUTRAL':
            conflict = True

    # also check if technical bias has traps, climax exhaustion, or caution
    if last_stage8 and last_stage8.get('technical_bias') is not None:
        tech_bias = str(last_stage8.get('technical_bias')).upper()
        if any(bad in tech_bias for bad in ('CAUTION', 'TRAP', 'CLIMAX', 'REJECTION')) and confirmed_bias != 'NEUTRAL':
            conflict = True

    # Final bias string
    final_bias = f"{confirmed_bias} WITH CAUTION" if conflict and confirmed_bias != 'NEUTRAL' else confirmed_bias
    print()
    print(f"TECHNICAL BIAS     : {last_stage8.get('technical_bias') if last_stage8 else 'UNKNOWN'}")
    if pcr_bias is not None:
        print(f"PCR                : {last_stage8.get('pcr'):.2f}")
        print(f"PCR BIAS           : {pcr_bias}")
    print(f"CONFLICT           : {'YES' if conflict else 'NO'}")
    print(f"FINAL BIAS         : {final_bias}")

    if last_stage8:
        print()
        print(f"LATEST CONFIDENCE  : {last_stage8.get('confidence') or 'UNKNOWN'}")
        print(f"LATEST QUALITY     : {last_stage8.get('signal_quality') or 'UNKNOWN'}")
        print(f"LATEST VOLUME      : {last_stage8.get('volume_status') or 'UNKNOWN'}")
        if last_stage8.get('volume_ratio') is not None:
            print(f"LATEST VOLUME RATIO: {last_stage8.get('volume_ratio')}")
        if last_stage8.get('pcr') is not None:
            pcr = last_stage8['pcr']
            if pcr > 1.10:
                pcr_dir = "bullish"
            elif pcr < 0.90:
                pcr_dir = "bearish"
            else:
                pcr_dir = "neutral"
            print(f"CONFLICTING FACTOR : PCR is {pcr_dir} at {pcr:.2f}")

        print()
        print("Latest Stage 8 Snapshot:")
        for k in ("pcr", "bullish_points", "bearish_points", "confidence", "signal_quality", "volume_ratio", "volume_status"):
            if last_stage8.get(k) is not None:
                print(f"  {k.upper():18}: {last_stage8.get(k)}")

    # State change
    if previous_state is None:
        prev = "INITIAL"
        change = "INITIAL STATE"
    else:
        prev = previous_state
        change = "NO CHANGE" if prev == confirmed_bias else f"{prev} -> {confirmed_bias}"

    print()
    print(f"PREVIOUS STAGE 9   : {prev}")
    print(f"CURRENT STAGE 9    : {confirmed_bias}")
    print(f"CHANGE             : {change}")

    print("=" * 80)
    print()

    return confirmed_bias


def run_wrapper(refresh_seconds, cycles, window, threshold, extra_args):
    # Resolve Stage 8 relative to this script, not the current working directory.
    # This prevents Stage 9 from failing when Stage 10 is launched from another folder.
    base_dir = Path(__file__).resolve().parent
    stage8_script = base_dir / "index_oi_scanner_stage8.py"

    if not stage8_script.exists():
        raise FileNotFoundError(
            f"Stage 8 script not found: {stage8_script}"
        )

    cmd = [
        sys.executable,
        "-u",
        str(stage8_script),
        "--refresh-seconds",
        str(refresh_seconds),
        "--cycles",
        str(cycles),
    ]
    cmd.extend(extra_args)

    print("Running Stage 8 (wrapped) with command:", " ".join(cmd))

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)

    stage8_block = []
    in_stage8 = False
    window_deque = deque(maxlen=window)
    last_stage8 = None
    previous_stage9 = None

    try:
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\n")
            print(line)

            # Detect start marker for the full Stage 8 cycle block.
            # include Stage 7 technical block, Option Structure, or the Stage 8 marker
            if MARKER in line or "OPTION STRUCTURE" in line or "STAGE 7 DATA" in line:
                if not in_stage8:
                    in_stage8 = True
                    stage8_block = []
                stage8_block.append(line)
                continue

            if in_stage8:
                stage8_block.append(line)

                # Block ends when we see the explicit analysis-only line.
                if "STAGE 8 IS ANALYSIS ONLY" in line:
                    # parse block
                    parsed = parse_stage8_block(stage8_block)
                    mb = parsed.get("market_bias")
                    if isinstance(mb, str) and mb.strip():
                        # normalize market bias to canonical tokens
                        m = mb.strip().upper()
                        if "BULL" in m:
                            m_norm = "BULLISH"
                        elif "BEAR" in m:
                            m_norm = "BEARISH"
                        elif "NEUTR" in m:
                            m_norm = "NEUTRAL"
                        else:
                            m_norm = m
                        parsed["market_bias"] = m_norm
                        window_deque.append(m_norm)
                        last_stage8 = parsed

                    else:
                        # A missing/malformed cycle is not a fresh observation.
                        # Do not reuse the prior completed report or bridge a
                        # confirmation window across unknown inputs.
                        window_deque.clear()
                        last_stage8 = None
                        print("STAGE 9 INPUT WARNING: invalid market bias; awaiting a fresh confirmation window.")

                    # Only print Stage 9 once the window is full
                    if len(window_deque) >= window:
                        previous_stage9 = print_stage9_report(list(window_deque), last_stage8, threshold, previous_stage9)

                    # done with this block
                    in_stage8 = False
                    stage8_block = []

        # Wait for process to exit normally.
        rc = proc.wait()
        print(f"Stage 8 process exited with code {rc}")
        return rc

    except KeyboardInterrupt:
        print("Interrupted by user.")
        return 130
    finally:
        # Always clean up Stage 8 so Stage 9 cannot leave a child process behind.
        terminate_child_process(proc)


def build_arg_parser():
    p = argparse.ArgumentParser(description="Stage 9 wrapper for index_oi_scanner_stage8.py: multi-cycle confirmation and market information report.")
    p.add_argument("--refresh-seconds", type=int, default=30)
    p.add_argument("--cycles", type=int, default=0, help="Number of Stage 8 refresh cycles to run (0 = indefinite).")
    p.add_argument("--window", type=int, default=3, help="Number of recent Stage 8 cycles to consider for confirmation.")
    p.add_argument("--threshold", type=int, default=2, help="Minimum count within window required to consider a bias as confirmed.")
    return p


if __name__ == '__main__':
    parser = build_arg_parser()
    args, unknown = parser.parse_known_args()

    if args.window < 1:
        parser.error("--window must be >= 1")
    if args.threshold < 1:
        parser.error("--threshold must be >= 1")
    if args.threshold > args.window:
        parser.error("--threshold cannot be greater than --window")

    # pass-through unknown args to Stage 8 (e.g., --index-name, --ltp-symbol)
    sys.exit(run_wrapper(args.refresh_seconds, args.cycles, args.window, args.threshold, unknown))


"""V16 rule set for the NIFTY paper engine (paper trading only, no orders).

Switched on with ``"strategy": {"rules_version": "v16"}`` in
production_config.json. With ``"v14_9"`` none of this code runs and the
engine behaves exactly as the original V14.9.

V16 keeps every V14.9 entry rule and changes only two things:

Entries
  * No new entries from 15:00 (V14.9 allowed them until the 15:20 cutoff).

Risk and exits (premium-only)
  * Stop = 9% of the option premium, clamped 8-18 points; on the NIFTY expiry
    day 12%, clamped 10-24 points. SCALP entries use the same risk as NORMAL.
  * Profit lock +0.2R once the option is up 1R, +0.8R once it is up 1.6R.
  * Trailing stop 0.8R below the peak once the option is up 2R.
  * Target 2.4R (2.8R when confidence is HIGH and quality STRONG),
    clamped 16-60 points.
  * Stagnation stop: after 20 minutes, exit if the first lock was never
    reached and the trade is not up at least 0.25R.
  * The exits that reacted to NIFTY's rolling 10-minute high/low and the
    delayed noise-band stop are not used: in the 61-day replay they cut trades
    that the plain premium stop, lock and trail kept.
"""

from __future__ import annotations

import sys

RULES_VERSION = "v16"
KNOWN_VERSIONS = ("v14_9", RULES_VERSION)

# ---- parameters (all in one place, documented in README_V14_9.md) ----
ENTRY_END = (15, 0)
NORMAL_RISK_PCT, NORMAL_RISK_MIN, NORMAL_RISK_MAX = 0.09, 8.0, 18.0
EXPIRY_RISK_PCT, EXPIRY_RISK_MIN, EXPIRY_RISK_MAX = 0.12, 10.0, 24.0
EMERGENCY_R = 1.30
NOISE_R = 0.25
TARGET_R, STRONG_TARGET_R = 2.4, 2.8
TARGET_MIN, TARGET_MAX = 16.0, 60.0
TIER1_R, TIER1_LOCK_R = 1.0, 0.2
TIER2_R, TIER2_LOCK_R = 1.6, 0.8
TRAIL_START_R, TRAIL_DISTANCE_R = 2.0, 0.8
STAGNATION_MINUTES = 20
STAGNATION_MIN_R = 0.25


def _engine(paper):
    return sys.modules[type(paper).__module__]


def _clamp(value, low, high):
    return max(low, min(high, value))


def normalize_version(value):
    """Return a known rules_version; anything else falls back to v14_9."""
    version = str(value or "v14_9").strip().lower()
    return version if version in KNOWN_VERSIONS else "v14_9"


def enabled(paper):
    return str(getattr(paper, "rules_version", "v14_9")).lower() == RULES_VERSION


def blocks_entry(paper, now):
    """V16 keeps the V14.9 entry rules but takes no new trade from 15:00."""
    return enabled(paper) and (now.hour, now.minute) >= ENTRY_END


# ---------------------------------------------------------------------------
# Risk setup, trailing and exits
# ---------------------------------------------------------------------------

def setup_risk(paper, option_ltp, report):
    """Replace the V14.9 stop/target with premium-based V16 levels."""
    eng = _engine(paper)
    premium = float(option_ltp)
    expiry_day = (paper.option_expiry_date is not None
                  and paper.option_expiry_date == paper.trade_entry_date)
    if expiry_day:
        risk = _clamp(premium * EXPIRY_RISK_PCT, EXPIRY_RISK_MIN, EXPIRY_RISK_MAX)
    else:
        risk = _clamp(premium * NORMAL_RISK_PCT, NORMAL_RISK_MIN, NORMAL_RISK_MAX)
    strong = (eng.normalize_label((report or {}).get("confidence")) == "HIGH"
              and eng.normalize_label((report or {}).get("signal_quality")) == "STRONG")
    target = _clamp(risk * (STRONG_TARGET_R if strong else TARGET_R), TARGET_MIN, TARGET_MAX)
    paper.v14_initial_risk_points = risk
    paper.stop_loss = premium - risk
    paper.v14_emergency_sl = premium - risk * EMERGENCY_R
    paper.target = premium + target
    paper.v14_sl_noise_buffer = risk * NOISE_R
    paper.v16_expiry_day = expiry_day
    print(f"[{paper._now()}] V16 RISK SETUP | OPTION={premium:.2f} | "
          f"SL={paper.stop_loss:.2f} ({risk:.1f}pts) | TARGET={paper.target:.2f} ({target:.1f}pts) | "
          f"EMERGENCY_SL={paper.v14_emergency_sl:.2f}")


def _notify(paper, option_ltp, nifty_ltp, old_sl, new_sl, reason):
    entry = float(paper.entry_price)
    print(f"[{paper._now()}] V16 {reason} | PEAK={paper.v14_peak_option:.2f} | SL={new_sl:.2f}")
    if paper._v14_should_notify_trailing(new_sl, reason):
        paper._v14_mark_trailing_notified(new_sl)
        paper.telegram_gui.trailing_sl_update({
            "trade_id": paper.current_trade_id, "option_type": paper.option_type,
            "strike": paper.option_strike, "option_symbol": paper.option_symbol,
            "entry_price": entry, "ltp": option_ltp, "nifty_ltp": nifty_ltp,
            "old_stop_loss": old_sl, "new_stop_loss": new_sl,
            "locked_points": new_sl - entry, "reason": reason,
        })


def update_trailing(paper, option_ltp, nifty_ltp=None):
    """Profit locks at 1R and 1.6R, then a 0.8R trail from 2R."""
    if option_ltp is None or paper.entry_price is None:
        return
    risk = float(paper.v14_initial_risk_points or 0.0)
    if risk <= 0:
        return
    ltp = float(option_ltp)
    entry = float(paper.entry_price)
    paper.v14_peak_option = max(float(paper.v14_peak_option or ltp), ltp)
    gain = paper.v14_peak_option - entry
    steps = []
    if gain >= TIER1_R * risk and not paper.v14_tier1_active:
        paper.v14_tier1_active = paper.v14_breakeven_active = True
        steps.append((entry + TIER1_LOCK_R * risk, "TIER1_PROFIT_LOCK"))
    if gain >= TIER2_R * risk and not paper.v14_tier2_active:
        paper.v14_tier2_active = True
        steps.append((entry + TIER2_LOCK_R * risk, "TIER2_PROFIT_LOCK"))
    if gain >= TRAIL_START_R * risk:
        floor = entry + (TIER2_LOCK_R if paper.v14_tier2_active else TIER1_LOCK_R) * risk
        reason = "TRAILING_UPDATE" if paper.v14_trailing_active else "TIER3_TRAILING_ACTIVATED"
        paper.v14_trailing_active = True
        steps.append((max(floor, paper.v14_peak_option - TRAIL_DISTANCE_R * risk), reason))
    for candidate, reason in steps:
        old = paper.v14_trailing_sl if paper.v14_trailing_sl is not None else paper.stop_loss
        if paper.v14_trailing_sl is None or candidate > paper.v14_trailing_sl:
            paper.v14_trailing_sl = candidate
            _notify(paper, ltp, nifty_ltp, old, candidate, reason)


def should_exit(paper, option_ltp, nifty_ltp, report, now):
    """Premium-only exits. The target is checked by the engine's monitor."""
    if paper.position != "LONG" or option_ltp is None:
        return False, None
    eng = _engine(paper)
    ltp = float(option_ltp)
    entry = float(paper.entry_price)
    risk = float(paper.v14_initial_risk_points or 0.0) or 1.0
    update_trailing(paper, ltp, nifty_ltp)
    if paper.v14_trailing_sl is not None and ltp <= paper.v14_trailing_sl:
        return True, "V14_TRAILING_SL" if paper.v14_trailing_active else "V14_PROFIT_LOCK"
    if paper.v14_emergency_sl is not None and ltp <= paper.v14_emergency_sl:
        return True, "V16_EMERGENCY_SL"   # gapped through the stop by 1.3R or more
    if paper.stop_loss is not None and ltp <= float(paper.stop_loss):
        return True, "V16_STOP"
    entry_dt = paper._parse_timestamp(paper.entry_time)
    if entry_dt is not None and entry_dt.tzinfo is None:
        entry_dt = entry_dt.replace(tzinfo=eng.IST)
    minutes = ((now - entry_dt).total_seconds() / 60.0) if entry_dt is not None else 0.0
    if (minutes >= STAGNATION_MINUTES and not paper.v14_tier1_active
            and ltp - entry < STAGNATION_MIN_R * risk):
        return True, "V16_STAGNATION"
    return False, None

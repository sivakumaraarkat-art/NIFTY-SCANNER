"""
Hero Zero Strategy Module
-------------------------

V14.8 paper-trading integration module.

Step 4A:
- Independent Hero Zero state
- Actual-expiry-day protection
- Premium range configuration
- No broker/live-order execution
- No V14.8 entry/exit changes yet

This module is intentionally standalone so that V14.8 can call it later
without creating circular imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo


IST = ZoneInfo("Asia/Kolkata")
HERO_ZERO_WINDOW_START = (14, 0)
HERO_ZERO_WINDOW_END = (15, 20)
HERO_ZERO_EXPIRY_EXIT_TIME = (15, 25)


@dataclass
class HeroZeroPosition:
    """Independent Hero Zero paper position state."""

    trade_id: Optional[str] = None
    position: Optional[str] = None       # LONG / SHORT
    entry_price: Optional[float] = None
    entry_time: Optional[datetime] = None

    stop_loss: Optional[float] = None
    target: Optional[float] = None

    strike: Optional[float] = None
    option_type: Optional[str] = None    # CE / PE
    option_symbol: Optional[str] = None
    expiry_date: Optional[date] = None

    entry_reason: Optional[str] = None


class HeroZeroStrategy:
    """
    Independent Hero Zero paper-trading strategy.

    IMPORTANT:
    This class does NOT place broker orders.

    V14.8 will call this module only after confirming that today is
    the actual NIFTY expiry day.
    """

    def __init__(
        self,
        min_premium: float = 5.0,
        max_premium: float = 25.0,
        final_window_start_hour: int = HERO_ZERO_WINDOW_START[0],
        final_window_start_minute: int = HERO_ZERO_WINDOW_START[1],
        final_window_end_hour: int = HERO_ZERO_WINDOW_END[0],
        final_window_end_minute: int = HERO_ZERO_WINDOW_END[1],
        max_simultaneous_positions: int = 1,
    ):
        # ---------------------------------------------------------
        # Strategy configuration
        # ---------------------------------------------------------

        self.enabled = True

        self.min_premium = float(min_premium)
        self.max_premium = float(max_premium)

        # Hero Zero becomes normally eligible from this time onward.
        self.final_window_start_hour = final_window_start_hour
        self.final_window_start_minute = final_window_start_minute
        self.final_window_end_hour = final_window_end_hour
        self.final_window_end_minute = final_window_end_minute

        # Independent risk guard.
        self.max_simultaneous_positions = max(
            1, int(max_simultaneous_positions)
        )

        # ---------------------------------------------------------
        # Independent Hero Zero position state
        # ---------------------------------------------------------

        self.position = HeroZeroPosition()

    # =============================================================
    # EXPIRY-DAY PROTECTION
    # =============================================================

    @staticmethod
    def is_actual_expiry_day(
        expiry_date: Optional[date],
        now: Optional[datetime] = None,
    ) -> bool:
        """
        Return True only when the supplied actual expiry date is today.

        IMPORTANT:
        No weekday assumption is used here.
        The expiry_date must come from actual NFO/instrument data.
        """

        if expiry_date is None:
            return False

        if now is None:
            now = datetime.now(IST)

        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)

        return expiry_date == now.date()

    # =============================================================
    # TIME WINDOW
    # =============================================================

    def is_final_expiry_window(
        self,
        now: Optional[datetime] = None,
    ) -> bool:
        """
        Check whether current time is inside the normal Hero Zero
        expiry-day activation window.

        Actual OI/momentum gates will be added later.
        """

        if now is None:
            now = datetime.now(IST)

        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)

        current_minutes = now.hour * 60 + now.minute
        start_minutes = (
            self.final_window_start_hour * 60
            + self.final_window_start_minute
        )

        end_minutes = (
            self.final_window_end_hour * 60
            + self.final_window_end_minute
        )

        return start_minutes <= current_minutes <= end_minutes

    # =============================================================
    # PREMIUM RANGE
    # =============================================================

    def is_premium_valid(self, option_ltp: Optional[float]) -> bool:
        """Return True when option premium is inside Hero Zero range."""

        if option_ltp is None:
            return False

        try:
            premium = float(option_ltp)
        except (TypeError, ValueError):
            return False

        return self.min_premium <= premium <= self.max_premium

    @staticmethod
    def is_expiry_exit_due(
        expiry_date: Optional[date],
        now: Optional[datetime] = None,
    ) -> bool:
        """Return True when an expiry position must be closed by the cutoff."""

        if expiry_date is None:
            return False

        now = now or datetime.now(IST)
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)

        if now.date() > expiry_date:
            return True

        return (
            now.date() == expiry_date
            and (now.hour, now.minute) >= HERO_ZERO_EXPIRY_EXIT_TIME
        )

    # =============================================================
    # STEP 4B ENTRY GATES
    # =============================================================

    @staticmethod
    def _label(value) -> str:
        return str(value or "").strip().upper()

    @staticmethod
    def _number(value) -> Optional[float]:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def is_oi_valid(self, report: dict, bias: str) -> bool:
        """Require directional PCR and Stage 9 OI scoring agreement."""

        pcr = self._number(report.get("pcr"))
        bullish_points = self._number(report.get("bullish_points"))
        bearish_points = self._number(report.get("bearish_points"))
        if pcr is None or bullish_points is None or bearish_points is None:
            return False
        if bias == "BULLISH":
            return pcr >= 1.0 and bullish_points > bearish_points
        if bias == "BEARISH":
            # Strict below 1.0 so a PCR of exactly 1.0 cannot pass both sides.
            return pcr < 1.0 and bearish_points > bullish_points
        return False

    def is_momentum_valid(self, report: dict, bias: str) -> bool:
        """Require aligned technical, confirmation, quality, and volume momentum."""

        volume_ratio = self._number(report.get("volume_ratio"))
        return (
            self._label(report.get("technical_bias")) == bias
            and self._label(report.get("bias_consistency"))
            in {"CONFIRMED", "STRONG"}
            and self._label(report.get("confidence")) in {"HIGH", "STRONG"}
            and self._label(report.get("signal_quality")) in {"HIGH", "STRONG"}
            and self._label(report.get("volume_status")) == "HIGH"
            and volume_ratio is not None
            and volume_ratio >= 1.5
        )

    def evaluate_entry(
        self,
        report: dict,
        bias: str,
        expiry_date: Optional[date],
        now: Optional[datetime] = None,
    ) -> tuple[bool, str]:
        """Evaluate only Hero Zero's independent expiry entry gates."""

        normalized_bias = self._label(bias)
        if not self.enabled:
            return False, "HERO_ZERO_DISABLED"
        if not self.is_actual_expiry_day(expiry_date, now):
            return False, "NOT_ACTUAL_EXPIRY_DAY"
        if not self.is_final_expiry_window(now):
            return False, "OUTSIDE_HERO_ZERO_WINDOW"
        if not self.can_open_position():
            return False, "HERO_ZERO_POSITION_OPEN"
        if normalized_bias not in {"BULLISH", "BEARISH"}:
            return False, "NON_DIRECTIONAL_BIAS"
        if not self.is_oi_valid(report, normalized_bias):
            return False, "OI_GATE_REJECTED"
        if not self.is_momentum_valid(report, normalized_bias):
            return False, "MOMENTUM_GATE_REJECTED"
        return True, "HERO_ZERO_GATES_PASSED"

    # =============================================================
    # POSITION STATE
    # =============================================================

    def has_position(self) -> bool:
        """Whether Hero Zero currently owns an active paper position."""

        return self.position.position is not None

    def can_open_position(self) -> bool:
        """
        Independent Hero Zero risk guard.

        This checks ONLY Hero Zero's own position.
        It does not inspect or block V14.8 NORMAL/SCALP.
        """

        if not self.enabled:
            return False

        if self.max_simultaneous_positions <= 0:
            return False

        return not self.has_position()

    def open_position(
        self,
        trade_id: str,
        direction: str,
        option_ltp: float,
        stop_loss: float,
        target: float,
        strike: float,
        option_type: str,
        option_symbol: str,
        expiry_date: date,
        entry_reason: str,
        now: Optional[datetime] = None,
    ) -> bool:
        """Open an independently managed Hero Zero paper position."""

        now = now or datetime.now(IST)
        if (
            not self.can_open_position()
            or not self.is_actual_expiry_day(expiry_date, now)
            or not self.is_final_expiry_window(now)
            or not self.is_premium_valid(option_ltp)
        ):
            return False

        self.position = HeroZeroPosition(
            trade_id=trade_id,
            position=direction,
            entry_price=float(option_ltp),
            entry_time=now,
            stop_loss=float(stop_loss),
            target=float(target),
            strike=float(strike),
            option_type=str(option_type).upper(),
            option_symbol=str(option_symbol),
            expiry_date=expiry_date,
            entry_reason=entry_reason,
        )
        return True

    def close_position(self) -> HeroZeroPosition:
        """Return the closing snapshot and clear Hero Zero's own state."""

        snapshot = self.position
        self.reset_position()
        return snapshot

    # =============================================================
    # POSITION RESET
    # =============================================================

    def reset_position(self) -> None:
        """Clear the independent Hero Zero position state."""

        self.position = HeroZeroPosition()

    # =============================================================
    # STATUS
    # =============================================================

    def status(self) -> dict:
        """Return a compact status snapshot for V14.8/GUI/Telegram."""

        return {
            "enabled": self.enabled,
            "strategy": "HERO ZERO",
            "min_premium": self.min_premium,
            "max_premium": self.max_premium,
            "window_start": f"{self.final_window_start_hour:02d}:{self.final_window_start_minute:02d}",
            "window_end": f"{self.final_window_end_hour:02d}:{self.final_window_end_minute:02d}",
            "has_position": self.has_position(),
            "trade_id": self.position.trade_id,
            "position": self.position.position,
            "entry_price": self.position.entry_price,
            "entry_time": self.position.entry_time,
            "strike": self.position.strike,
            "option_type": self.position.option_type,
            "option_symbol": self.position.option_symbol,
            "expiry_date": self.position.expiry_date,
        }


__all__ = [
    "HERO_ZERO_EXPIRY_EXIT_TIME",
    "HERO_ZERO_WINDOW_END",
    "HERO_ZERO_WINDOW_START",
    "HeroZeroPosition",
    "HeroZeroStrategy",
]
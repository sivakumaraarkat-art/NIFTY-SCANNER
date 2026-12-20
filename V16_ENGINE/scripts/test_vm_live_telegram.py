"""
Quick script to test live Telegram delivery directly on the VM.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import datetime
import time
from scripts.telegram_gui import get_telegram_gui

def main():
    gui = get_telegram_gui()
    print(f"Configured: {gui.configured}")
    print(f"Bot Token Present: {bool(gui.bot_token)}")
    print(f"Chat ID: {gui.chat_id}")

    if not gui.configured:
        print("ERROR: Telegram is not properly configured. Check .credentials.json.")
        return

    print("\n[1/4] Sending Live Test Entry...")
    gui.paper_entry({
        "trade_id": "VM-TEST-001",
        "entry_mode": "NORMAL",
        "option_type": "CE",
        "strike": 24650,
        "expiry": "08OCT2026",
        "entry_price": 125.50,
        "target": 161.50,
        "stop_loss": 100.50,
        "nifty_ltp": "24,620.40",
        "support": 24580,
        "resistance": 24690,
        "bias": "BULLISH",
        "consistency": "CONFIRMED",
        "confidence": "HIGH",
        "quality": "STRONG",
        "volume": "HIGH",
        "volume_ratio": 1.65,
        "pcr": 1.18,
        "entry_reason": "Live VM Production Verification",
        "entry_time": datetime.now(),
    })
    time.sleep(1)

    print("[2/4] Sending Live Test Profit Lock...")
    gui.trailing_sl_update({
        "trade_id": "VM-TEST-001",
        "option_type": "CE",
        "strike": 24650,
        "entry_price": 125.50,
        "ltp": 148.00,
        "old_stop_loss": 100.50,
        "new_stop_loss": 137.50,
        "locked_points": 12.00,
        "nifty_ltp": 24665.20,
        "reason": "PROFIT_LOCK",
    })
    time.sleep(1)

    print("[3/4] Sending Live Test Target Exit...")
    gui.trade_exit({
        "trade_id": "VM-TEST-001",
        "option_type": "CE",
        "strike": 24650,
        "entry_price": 125.50,
        "exit_price": 161.50,
        "target": 161.50,
        "stop_loss": 137.50,
        "pnl": 1800.00,
        "lot_size": 50,
        "duration_seconds": 480,
        "exit_time": datetime.now(),
        "reason": "TARGET_HIT",
    })
    time.sleep(1)

    print("[4/4] Sending Live Test Daily Summary...")
    gui.session_summary({
        "trade_date": datetime.now().strftime("%Y-%m-%d"),
        "open_pnl": 0.0,
        "total_trades": 1,
        "winners": 1,
        "losers": 0,
        "gross_profit": 1800.0,
        "gross_loss": 0.0,
        "closed_pnl": 1800.0,
        "trades": [{
            "option_type": "CE",
            "strike": 24650,
            "entry_price": 125.50,
            "exit_price": 161.50,
            "entry_time": datetime.now().strftime("%Y-%m-%d 10:15:00"),
            "exit_time": datetime.now().strftime("%Y-%m-%d 10:23:00"),
            "pnl": 1800.00,
            "lot_size": 50,
            "exit_reason": "TARGET_HIT",
        }]
    })

    idle = gui.wait_until_idle(timeout=15)
    print(f"\nCompleted! All messages delivered to Telegram: {idle}")

if __name__ == "__main__":
    main()

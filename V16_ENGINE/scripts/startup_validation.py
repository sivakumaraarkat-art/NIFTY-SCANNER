#!/usr/bin/env python3
"""
Startup validation checks for the active V14.8 paper trading setup.
Run this before market hours to verify credentials, config, dependencies,
CSV access, Telegram configuration, and Zerodha connectivity.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_shared_access_token() -> str:
    for token_path in (
        Path("/home/ubuntu/NiftyScanner/.kite_access_token"),
        Path("D:/NiftyScanner/.kite_access_token"),
        PROJECT_ROOT.parent / ".kite_access_token",
        PROJECT_ROOT / ".kite_access_token",
    ):
        if token_path.exists():
            return token_path.read_text(encoding="utf-8").strip()
    return ""


def check_credentials():
    print("\n" + "=" * 60)
    print("1️⃣  CHECKING CREDENTIALS")
    print("=" * 60)

    issues = []
    creds = {}
    creds_path = PROJECT_ROOT / ".credentials.json"
    if creds_path.exists():
        try:
            with creds_path.open("r", encoding="utf-8") as fh:
                creds = json.load(fh)
        except json.JSONDecodeError as exc:
            issues.append(f"❌ .credentials.json is invalid JSON: {exc}")
            return issues
    else:
        print("⚠️  .credentials.json not found - checking environment variables and token file...")

    tg = creds.get("telegram", {}) if isinstance(creds, dict) else {}
    telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN") or tg.get("bot_token")
    telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID") or tg.get("chat_id")
    if telegram_bot_token:
        print("✅ Telegram bot_token found")
    else:
        issues.append("❌ Telegram bot_token not configured")
    if telegram_chat_id:
        print("✅ Telegram chat_id found")
    else:
        issues.append("❌ Telegram chat_id not configured")

    zerodha = creds.get("zerodha", {}) if isinstance(creds, dict) else {}
    zerodha_api_key = (
        os.getenv("KITE_API_KEY")
        or os.getenv("ZERODHA_API_KEY")
        or zerodha.get("api_key")
        or zerodha.get("kite_api_key")
        or zerodha.get("zerodha_api_key")
    )
    zerodha_access_token = (
        os.getenv("KITE_ACCESS_TOKEN")
        or os.getenv("ZERODHA_ACCESS_TOKEN")
        or zerodha.get("access_token")
        or zerodha.get("kite_access_token")
        or zerodha.get("zerodha_access_token")
    )
    if not zerodha_access_token:
        zerodha_access_token = load_shared_access_token()

    if zerodha_api_key:
        print("✅ Zerodha api_key found")
    else:
        issues.append("❌ Zerodha/Kite API key not configured")
    if zerodha_access_token:
        print("✅ Zerodha access_token found")
    else:
        issues.append("❌ Zerodha/Kite access_token not configured")

    return issues


def check_config_file():
    print("\n" + "=" * 60)
    print("2️⃣  CHECKING CONFIGURATION FILE")
    print("=" * 60)

    issues = []
    config_path = PROJECT_ROOT / "production_config.json"
    if not config_path.exists():
        issues.append("❌ production_config.json not found")
        return issues

    print("✅ production_config.json found")

    try:
        with config_path.open("r", encoding="utf-8") as fh:
            config = json.load(fh)

        print("✅ production_config.json is valid JSON")
        required_sections = ["trading", "market_hours", "monitoring", "contracts", "paper_trading", "postgres"]
        for section in required_sections:
            if section in config:
                print(f"✅ [{section}] section found")
            else:
                issues.append(f"❌ [{section}] section missing in production_config.json")

        trading = config.get("trading", {})
        if trading.get("lot_size") and int(trading.get("lot_size", 0)) > 0:
            print(f"✅ Lot size: {trading.get('lot_size')}")
        else:
            issues.append("❌ Invalid lot_size in production_config.json")

        if trading.get("sl_points") and float(trading.get("sl_points", 0)) > 0:
            print(f"✅ SL points: {trading.get('sl_points')}")
        else:
            issues.append("❌ Invalid sl_points in production_config.json")

        contracts = config.get("contracts", {})
        try:
            premium_min = float(contracts.get("premium_min", 0))
            premium_max = float(contracts.get("premium_max", 0))
            search_points = float(contracts.get("search_points", 0))
            if premium_min <= 0 or premium_max < premium_min or search_points <= 0:
                raise ValueError
            print(f"✅ Contract premium range: ₹{premium_min:.0f}-₹{premium_max:.0f}")
            print(f"✅ Contract search range: {search_points:.0f} points")
        except (TypeError, ValueError):
            issues.append("❌ Invalid contracts premium/search configuration")

        hours = config.get("market_hours", {})
        for time_key in ["market_open", "market_close", "entry_cutoff", "force_exit_time"]:
            if hours.get(time_key):
                print(f"✅ {time_key}: {hours.get(time_key)}")
            else:
                issues.append(f"❌ {time_key} missing in market_hours")
    except json.JSONDecodeError as exc:
        issues.append(f"❌ production_config.json is invalid JSON: {exc}")

    return issues


def check_dependencies():
    print("\n" + "=" * 60)
    print("3️⃣  CHECKING PYTHON DEPENDENCIES")
    print("=" * 60)

    issues = []
    for module_name, description in [("requests", "Telegram API"), ("kiteconnect", "Zerodha Kite API")]:
        try:
            __import__(module_name)
            print(f"✅ {module_name} ({description})")
        except ImportError:
            issues.append(f"❌ {module_name} not installed - needed for {description}")
    return issues


def check_csv_path():
    print("\n" + "=" * 60)
    print("4️⃣  CHECKING CSV OUTPUT PATH")
    print("=" * 60)

    issues = []
    try:
        with (PROJECT_ROOT / "production_config.json").open("r", encoding="utf-8") as fh:
            config = json.load(fh)

        csv_template = config.get("paper_trading", {}).get("csv_path", "csv/paper_trades_stage10.csv")
        csv_path = PROJECT_ROOT / csv_template.replace("{date}", datetime.now(IST).strftime("%Y%m%d"))
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("a", encoding="utf-8"):
            pass
        print(f"✅ CSV path is writable: {csv_template}")
    except Exception as exc:
        issues.append(f"❌ Cannot write to CSV path: {exc}")
    return issues


def check_telegram_connection():
    print("\n" + "=" * 60)
    print("5️⃣  TESTING TELEGRAM CONNECTION")
    print("=" * 60)

    issues = []
    try:
        from telegram_gui_v14_7 import get_telegram_gui

        tg = get_telegram_gui()
        if not tg.configured:
            issues.append("❌ Telegram not configured - check credentials")
        else:
            print("✅ Telegram is configured")
            if os.getenv("STAGE10_SEND_VALIDATION_MESSAGE", "").lower() in {"1", "true", "yes"}:
                if tg.send_sync("Stage 10 startup validation OK (test message)"):
                    print("✅ Telegram connection successful - test message sent")
                else:
                    issues.append("⚠️  Telegram configured but send failed")
            else:
                print("ℹ️  Telegram send test skipped (set STAGE10_SEND_VALIDATION_MESSAGE=1 to enable)")
    except Exception as exc:
        issues.append(f"❌ Telegram test error: {exc}")
    return issues


def check_market_connection():
    print("\n" + "=" * 60)
    print("6️⃣  TESTING ZERODHA CONNECTION")
    print("=" * 60)

    issues = []
    try:
        from kiteconnect import KiteConnect

        api_key = os.getenv("KITE_API_KEY") or os.getenv("ZERODHA_API_KEY")
        access_token = os.getenv("KITE_ACCESS_TOKEN") or os.getenv("ZERODHA_ACCESS_TOKEN")

        if not api_key or not access_token:
            creds_path = PROJECT_ROOT / ".credentials.json"
            try:
                with creds_path.open("r", encoding="utf-8") as fh:
                    creds = json.load(fh)
                zerodha = creds.get("zerodha", {})
                api_key = api_key or zerodha.get("api_key") or zerodha.get("kite_api_key") or zerodha.get("zerodha_api_key")
                access_token = access_token or zerodha.get("access_token") or zerodha.get("kite_access_token") or zerodha.get("zerodha_access_token")
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                pass

        if not access_token:
            access_token = load_shared_access_token()

        if not api_key or not access_token:
            issues.append("❌ Zerodha credentials not found")
            return issues

        kite = KiteConnect(api_key=api_key)
        kite.set_access_token(access_token)
        try:
            instruments = kite.quote(["NSE:NIFTY 50", "NSE:NIFTY"])
            if instruments:
                quote = instruments.get("NSE:NIFTY 50") or instruments.get("NSE:NIFTY")
                ltp = quote["last_price"] if quote else None
                if ltp is None:
                    issues.append("⚠️  Zerodha connected but no NIFTY LTP received")
                    return issues
                print(f"✅ Zerodha connection successful - NIFTY LTP: ₹{ltp:.2f}")
            else:
                issues.append("⚠️  Zerodha connected but no quote data received")
        except Exception as exc:
            issues.append(f"⚠️  Zerodha quote error: {exc}")
    except ImportError:
        issues.append("❌ kiteconnect not installed")
    except Exception as exc:
        issues.append(f"❌ Zerodha connection error: {exc}")
    return issues


def main():
    print("\n")
    print("╔════════════════════════════════════════════════════════════╗")
    print("║     STAGE 10 - PRODUCTION STARTUP VALIDATION               ║")
    print("║     Monday Trading Setup Checklist                         ║")
    print("╚════════════════════════════════════════════════════════════╝")
    print()
    print(f"Validation Time: {datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST')}")

    all_issues = []
    all_issues.extend(check_credentials())
    all_issues.extend(check_config_file())
    all_issues.extend(check_dependencies())
    all_issues.extend(check_csv_path())
    all_issues.extend(check_telegram_connection())
    all_issues.extend(check_market_connection())

    print("\n" + "=" * 60)
    print("VALIDATION SUMMARY")
    print("=" * 60)
    if not all_issues:
        print("\n✅ ✅ ✅ ALL CHECKS PASSED ✅ ✅ ✅")
        print("\n🚀 V14.8 paper trading is ready")
        print("\nYou can run:")
        print("   .\\.venv\\Scripts\\python.exe .\\scripts\\NIFTY_V14_8_PAPER_FINAL_DB_SNAPSHOT.py --config-path .\\production_config.json")
        return 0

    print(f"\n❌ {len(all_issues)} ISSUE(S) FOUND:")
    print()
    for index, issue in enumerate(all_issues, 1):
        print(f"  {index}. {issue}")
    print()
    print("⚠️  Fix the above issues before tomorrow's run")
    return 1


if __name__ == "__main__":
    sys.exit(main())
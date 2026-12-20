#!/usr/bin/env python3
"""
Automated Zerodha Kite Connect Access Token Generator.
Generates access token without manual browser interaction using TOTP (pyotp).
Includes automatic weekend and NSE holiday detection.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

IST = timezone(timedelta(hours=5, minutes=30))

try:
    import pyotp
except ImportError:
    print("ERROR: pyotp is not installed. Run: python -m pip install pyotp")
    sys.exit(1)

try:
    import requests
except ImportError:
    print("ERROR: requests is not installed. Run: python -m pip install requests")
    sys.exit(1)

try:
    from kiteconnect import KiteConnect
except ImportError:
    print("ERROR: kiteconnect is not installed. Run: python -m pip install kiteconnect")
    sys.exit(1)


def find_credentials_file():
    candidates = [
        Path("/home/ubuntu/NiftyScanner/.credentials.json"),
        Path(__file__).resolve().parent.parent / ".credentials.json",
        Path("/home/ubuntu/NiftyScanner/nifty_v14_7/.credentials.json"),
        Path("D:/NiftyScanner/.credentials.json"),
        Path("D:/NiftyScanner/VM/nifty_v14_7/.credentials.json"),
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def find_holidays_file():
    candidates = [
        Path("/home/ubuntu/NiftyScanner/market_holidays.json"),
        Path(__file__).resolve().parent.parent / "market_holidays.json",
        Path("/home/ubuntu/NiftyScanner/nifty_v14_7/market_holidays.json"),
        Path("D:/NiftyScanner/market_holidays.json"),
        Path("D:/NiftyScanner/VM/nifty_v14_7/market_holidays.json"),
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def get_nse_holiday_name(check_date=None):
    """Return holiday name if check_date is an NSE holiday, else None."""
    if check_date is None:
        check_date = datetime.now(IST).date()

    holidays_file = find_holidays_file()
    if not holidays_file:
        return None

    try:
        with open(holidays_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        holidays = data.get("holidays", [])
        date_str = check_date.isoformat()
        for item in holidays:
            if isinstance(item, dict) and item.get("date") == date_str:
                return item.get("name", "NSE Scheduled Holiday")
    except Exception as exc:
        print(f"WARNING: Could not parse market_holidays.json: {exc}")

    return None


def is_market_holiday_or_weekend(check_dt=None):
    """Check if date is a weekend or listed NSE holiday."""
    if check_dt is None:
        check_dt = datetime.now(IST)

    # Check weekend (5 = Saturday, 6 = Sunday)
    if check_dt.weekday() >= 5:
        day_name = check_dt.strftime("%A")
        return True, f"Weekend ({day_name})"

    # Check NSE holiday
    holiday_name = get_nse_holiday_name(check_dt.date())
    if holiday_name:
        return True, f"NSE Holiday ({holiday_name})"

    return False, None


def load_credentials():
    cred_file = find_credentials_file()
    if not cred_file:
        raise FileNotFoundError("Could not find .credentials.json file.")

    with open(cred_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    return data.get("zerodha", {}), data.get("telegram", {})


def send_telegram_alert(bot_token, chat_id, message):
    if not bot_token or not chat_id:
        return
    if isinstance(chat_id, (list, tuple, set)):
        chat_ids = [str(c).strip() for c in chat_id if str(c).strip()]
    elif isinstance(chat_id, str):
        chat_ids = [c.strip() for c in chat_id.replace(";", ",").split(",") if c.strip()]
    else:
        chat_ids = [str(chat_id).strip()]

    for cid in chat_ids:
        try:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            resp = requests.post(
                url,
                json={"chat_id": cid, "text": message, "parse_mode": "HTML"},
                timeout=8,
            )
            if resp.status_code == 200:
                print(f"✓ Telegram notification delivered to {cid}.")
        except Exception as exc:
            print(f"WARNING: Telegram notification to {cid} failed: {exc}")


def generate_access_token(totp_secret_override=None, force=False):
    now_ist = datetime.now(IST)
    time_str = now_ist.strftime("%Y-%m-%d %H:%M:%S IST")

    # Check weekend and holiday unless forced
    is_closed, closed_reason = is_market_holiday_or_weekend(now_ist)
    if is_closed and not force:
        print(f"[{time_str}] Market is closed today: {closed_reason}.")
        print("Skipping Kite token generation. Use --force to generate anyway.")
        return True

    zerodha, telegram = load_credentials()
    bot_token = telegram.get("bot_token")
    chat_id = telegram.get("chat_ids") or telegram.get("chat_id")

    user_id = os.getenv("KITE_USER_ID") or zerodha.get("user_id")
    password = os.getenv("KITE_PASSWORD") or zerodha.get("password")
    api_key = os.getenv("KITE_API_KEY") or zerodha.get("api_key")
    api_secret = os.getenv("KITE_API_SECRET") or zerodha.get("api_secret")
    totp_secret = (
        totp_secret_override
        or os.getenv("KITE_TOTP_SECRET")
        or os.getenv("TOTP_SECRET")
        or zerodha.get("totp_secret")
        or zerodha.get("totp_secreate")
        or zerodha.get("totp_key")
        or zerodha.get("totp")
    )

    missing = []
    if not user_id:
        missing.append("user_id")
    if not password:
        missing.append("password")
    if not api_key:
        missing.append("api_key")
    if not api_secret:
        missing.append("api_secret")
    if not totp_secret:
        missing.append("totp_secret")

    if missing:
        error_msg = (
            f"❌ Missing required Zerodha credentials in .credentials.json: {', '.join(missing)}\n"
            f"Please ensure 'totp_secret' is set in .credentials.json under 'zerodha'."
        )
        print(error_msg)
        send_telegram_alert(bot_token, chat_id, error_msg)
        return False

    # Clean totp_secret of any spaces/dashes
    totp_secret = str(totp_secret).replace(" ", "").replace("-", "").strip().upper()

    print(f"[{time_str}] Starting automated login for {user_id}...")

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    })

    # 1. Login with user_id & password
    try:
        login_resp = session.post(
            "https://kite.zerodha.com/api/login",
            data={"user_id": user_id, "password": password},
            timeout=12,
        )
        login_data = login_resp.json()
    except Exception as exc:
        err = f"❌ Network error during Zerodha login step: {exc}"
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    if login_data.get("status") != "success":
        msg = login_data.get("message", "Unknown login error")
        err = f"❌ Zerodha login rejected: {msg}"
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    request_id = login_data.get("data", {}).get("request_id")
    if not request_id:
        err = "❌ Failed to obtain request_id from Zerodha login response."
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    print("✓ Step 1: User credentials accepted, request_id obtained.")

    # 2. Generate dynamic TOTP
    try:
        totp = pyotp.TOTP(totp_secret)
        twofa_value = totp.now()
    except Exception as exc:
        err = f"❌ Failed to generate TOTP with provided totp_secret: {exc}"
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    # 3. Two-factor authentication
    try:
        twofa_resp = session.post(
            "https://kite.zerodha.com/api/twofa",
            data={
                "user_id": user_id,
                "request_id": request_id,
                "twofa_value": twofa_value,
                "twofa_type": "totp",
                "skip_session": "",
            },
            timeout=12,
        )
        twofa_data = twofa_resp.json()
    except Exception as exc:
        err = f"❌ Network error during Zerodha 2FA step: {exc}"
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    if twofa_data.get("status") != "success":
        msg = twofa_data.get("message", "Invalid TOTP or 2FA error")
        err = f"❌ Zerodha 2FA verification failed: {msg}"
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    print("✓ Step 2: 2FA TOTP verified successfully.")

    # 4. Request OAuth redirect URL and follow redirect chain to get request_token
    request_token = None
    connect_url = f"https://kite.zerodha.com/connect/login?api_key={api_key}&v=3"
    current_url = connect_url
    max_hops = 5

    try:
        for hop in range(max_hops):
            redirect_resp = session.get(current_url, allow_redirects=False, timeout=12)
            location = redirect_resp.headers.get("Location")
            if not location:
                break

            parsed_url = urlparse(location)
            query_params = parse_qs(parsed_url.query)
            if "request_token" in query_params:
                request_token = query_params["request_token"][0]
                break

            if location.startswith("/"):
                current_url = f"https://kite.zerodha.com{location}"
            else:
                current_url = location

    except Exception as exc:
        err = f"❌ Network error fetching Kite Connect redirect: {exc}"
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    if not request_token:
        err = f"❌ Failed to capture request_token after {max_hops} redirect hops."
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    print(f"✓ Step 3: Request token captured successfully ({request_token[:8]}...).")

    # 5. Exchange request token for access token
    try:
        kite = KiteConnect(api_key=api_key)
        session_data = kite.generate_session(request_token, api_secret=api_secret)
        access_token = session_data.get("access_token")
    except Exception as exc:
        err = f"❌ Kite generate_session failed: {exc}"
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    if not access_token:
        err = "❌ Access token missing from generate_session response."
        print(err)
        send_telegram_alert(bot_token, chat_id, err)
        return False

    # 6. Save access token ONLY to the shared root directory
    if Path("/home/ubuntu/NiftyScanner").exists():
        target_token_file = Path("/home/ubuntu/NiftyScanner/.kite_access_token")
    elif Path("D:/NiftyScanner").exists():
        target_token_file = Path("D:/NiftyScanner/.kite_access_token")
    else:
        target_token_file = Path(__file__).resolve().parent.parent.parent / ".kite_access_token"

    try:
        target_token_file.parent.mkdir(parents=True, exist_ok=True)
        target_token_file.write_text(access_token, encoding="utf-8")
        try:
            os.chmod(target_token_file, 0o600)
        except OSError:
            pass
        print(f"✅ Access token saved exclusively to shared folder: {target_token_file}")
    except Exception as exc:
        print(f"WARNING: Could not save to {target_token_file}: {exc}")

    masked_token = access_token[:6] + "..." + access_token[-4:]
    success_msg = (
        f"🔑 <b>Zerodha Kite Access Token Generated</b>\n"
        f"👤 User: <code>{user_id}</code>\n"
        f"🎟 Token: <code>{masked_token}</code>\n"
        f"🕒 Time: {time_str}\n"
        f"✅ Status: <b>READY FOR TODAY'S SESSION</b>"
    )
    send_telegram_alert(bot_token, chat_id, success_msg)
    print("=" * 60)
    print("✅ Automated authentication succeeded! Token is active.")
    print("=" * 60)
    return True


def main():
    parser = argparse.ArgumentParser(description="Automated Zerodha Kite Connect token generator")
    parser.add_argument("--totp-secret", help="Zerodha TOTP base32 secret (optional override)")
    parser.add_argument("--force", action="store_true", help="Force token generation even on weekends/holidays")
    args = parser.parse_args()

    success = generate_access_token(totp_secret_override=args.totp_secret, force=args.force)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()

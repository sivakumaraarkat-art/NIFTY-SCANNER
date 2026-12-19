"""
generate_weekly_audit.py
═════════════════════════════════════════════════════════════════
Weekly Trade Audit & P&L Report Generator
  • Aggregates all Intraday & BTST Option trade signals from the past 7 days.
  • Deduplicates recurring 30-minute scan entries.
  • Auto-calculates Trade Start Time, Trade End Time, Actual Exit Price (₹),
    Realized Actual P&L (₹), Return %, and Audit Status.
  • Exports structured Weekly_Trade_Audit_YYYY-MM-DD.xlsx spreadsheet.
  • Uploads Excel workbook to Google Drive.
  • Dispatches Weekly P&L Summary + Excel document file to Telegram.
"""

import os
import sys
import json
import pandas as pd
from pathlib import Path
from datetime import datetime, timedelta

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DIVIDER = "──────────────────────"

try:
    from src.scanners.options_data_provider import get_kite_client, get_nfo_instruments
except ImportError:
    def get_kite_client():
        return None
    def get_nfo_instruments(kite):
        return []


def upload_to_google_drive(output_file: str) -> bool:
    """Upload the generated workbook to Google Drive using OAuth or a service account."""
    from dotenv import load_dotenv
    load_dotenv()

    auth_mode = os.getenv("GDRIVE_AUTH_MODE", "oauth").strip().lower()
    folder_id = os.getenv("GDRIVE_FOLDER_ID")
    if not folder_id:
        print("Skipping Google Drive upload: GDRIVE_FOLDER_ID is not set.")
        return False

    try:
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError:
        print("Failed to upload to Google Drive: Missing required Python packages.")
        print("Run: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib")
        return False

    try:
        if auth_mode in {"service_account", "service-account"}:
            creds_file = os.getenv("GDRIVE_CREDENTIALS_FILE")
            if not creds_file or not os.path.exists(creds_file):
                print(f"Missing Google Drive service-account file: {creds_file}")
                return False

            from google.oauth2.service_account import Credentials
            creds = Credentials.from_service_account_file(
                creds_file,
                scopes=["https://www.googleapis.com/auth/drive.file"],
            )
            service = build("drive", "v3", credentials=creds)
            print("Using Google Drive service-account auth.")

        elif auth_mode in {"oauth", "user", "desktop"}:
            client_secret_file = os.getenv("GDRIVE_CLIENT_SECRET_FILE") or os.getenv("GDRIVE_CREDENTIALS_FILE")
            token_file = os.getenv("GDRIVE_TOKEN_FILE", "google_drive_token.json")
            if not client_secret_file or not os.path.exists(client_secret_file):
                print(f"Missing Google Drive OAuth client secret file: {client_secret_file}")
                return False

            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials as GoogleCredentials
            from google_auth_oauthlib.flow import InstalledAppFlow

            scopes = ["https://www.googleapis.com/auth/drive.file"]
            creds = None
            if os.path.exists(token_file):
                creds = GoogleCredentials.from_authorized_user_file(token_file, scopes)

            if not creds or not creds.valid:
                refreshed = False
                if creds and creds.expired and creds.refresh_token:
                    try:
                        creds.refresh(Request())
                        with open(token_file, "w", encoding="utf-8") as token_handle:
                            token_handle.write(creds.to_json())
                        refreshed = True
                    except Exception as refresh_err:
                        print(f"Google Drive OAuth token refresh failed: {refresh_err}")

                if not refreshed:
                    can_open_browser = sys.stdin.isatty() and (sys.platform.startswith("win") or bool(os.getenv("DISPLAY")))
                    if not can_open_browser:
                        print(
                            "Google Drive OAuth token expired/revoked and cannot launch browser on headless VM. "
                            "Run 'python google_drive_oauth_setup.py' locally to re-authenticate and sync "
                            "google_drive_token.json (publish OAuth consent screen to Production in Google Cloud "
                            "Console to avoid 7-day Testing token expiry)."
                        )
                        return False
                    flow = InstalledAppFlow.from_client_secrets_file(client_secret_file, scopes)
                    creds = flow.run_local_server(port=0)
                    with open(token_file, "w", encoding="utf-8") as token_handle:
                        token_handle.write(creds.to_json())

            service = build("drive", "v3", credentials=creds)
            print("Using Google Drive OAuth user auth.")

        else:
            print(f"Unsupported GDRIVE_AUTH_MODE '{auth_mode}'. Use 'oauth' or 'service_account'.")
            return False

    except Exception as auth_error:
        print(f"Google Drive auth setup failed: {auth_error}")
        return False

    try:
        file_metadata = {
            "name": output_file,
            "parents": [folder_id]
        }

        media = MediaFileUpload(
            output_file,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            resumable=True,
        )

        uploaded_file = service.files().create(
            body=file_metadata,
            media_body=media,
            fields="id, webViewLink",
            supportsAllDrives=True,
        ).execute()

        print("Successfully uploaded to Google Drive!")
        print(f"Google Drive Link: {uploaded_file.get('webViewLink')}")
        return True

    except Exception as gd_e:
        print(f"Google Drive upload failed: {gd_e}")
        return False


def format_contract_display(c: dict) -> str:
    """Format contract cleanly for mobile Telegram view & Excel (e.g. RELIANCE 1180 CE or NIFTY 22500 CE)."""
    symbol = str(c.get("symbol", "")).upper()
    strike = c.get("strike")
    opt_type = str(c.get("option_type", c.get("type", "CE"))).upper()

    if strike and opt_type in {"CE", "PE"}:
        try:
            strike_val = float(strike)
            strike_str = f"{strike_val:g}"
        except (ValueError, TypeError):
            strike_str = str(strike)
        return f"{symbol} {strike_str} {opt_type}"

    raw = str(c.get("option_symbol", ""))
    if raw and raw != symbol:
        return raw
    return symbol


def generate_weekly_audit_excel():
    log_dir = Path("logs")
    if not log_dir.exists():
        print("No logs directory found.")
        return

    kite = get_kite_client()
    instruments = get_nfo_instruments(kite) if kite else []
    token_map = {i["tradingsymbol"]: i["instrument_token"] for i in instruments}

    # Load Intraday State as Ground Truth
    intraday_state = {}
    state_file = log_dir / "intraday_trade_state.json"
    if state_file.exists():
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                s_data = json.load(f)
                intraday_state = s_data.get("trades", {})
        except Exception:
            pass

    all_signals = []
    total_signals = 0
    total_wins = 0
    total_capital = 0.0
    total_pnl = 0.0
    seen_keys = set()

    cutoff_date = datetime.now() - timedelta(days=7)

    # Sweep all JSON logs
    for log_file in sorted(log_dir.glob("*.json"), key=lambda f: f.stat().st_mtime):
        try:
            mtime = datetime.fromtimestamp(log_file.stat().st_mtime)
            if mtime < cutoff_date:
                continue

            filename = log_file.name
            if "intraday" in filename or "hero" in filename or "sensex" in filename or "nifty" in filename:
                strategy = "INTRADAY OPTIONS"
                is_btst = False
            elif "btst" in filename:
                strategy = "BTST OPTIONS"
                is_btst = True
            else:
                continue

            date_key = mtime.strftime('%Y-%m-%d')

            # Calculate trade start & end times cleanly
            date_digits = mtime.strftime('%Y%m%d')
            if is_btst:
                # BTST Entry is always 03:00 PM IST (afternoon scan)
                start_time_str = mtime.strftime('%Y-%m-%d 03:00 PM')
                # BTST Exit Window is Next Trading Morning (09:15 AM - 11:30 AM IST)
                days_to_add = 3 if mtime.weekday() == 4 else 1  # Skip weekend if Friday
                next_day = mtime + timedelta(days=days_to_add)
                end_time_str = next_day.strftime('%Y-%m-%d 11:30 AM')
            else:
                # Intraday Entry is the scan time (e.g. 09:50 AM)
                start_time_str = mtime.strftime('%Y-%m-%d %I:%M %p')
                # Intraday Exit is Same Day Market Close at 03:30 PM IST
                end_time_str = mtime.strftime('%Y-%m-%d 03:30 PM')

            with open(log_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            candidates = []
            if "selected_candidates" in data:
                candidates = data["selected_candidates"]
            elif "candidates" in data:
                candidates = data["candidates"]
            elif "stocks" in data and "index" in data:
                candidates = data["stocks"] + data["index"]
            elif "results" in data and "stocks" in data["results"]:
                candidates = data["results"]["stocks"] + data["results"].get("index", [])

            for c in candidates:
                if isinstance(c, dict) and "symbol" in c:
                    symbol = c.get("symbol", "")
                    opt_type = c.get("option_type", "CE")
                    opt_sym = c.get("option_symbol") or f"{symbol}_{c.get('strike', '')}_{opt_type}"

                    dedup_key = (date_key, strategy, opt_sym)
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)

                    total_signals += 1
                    entry = float(c.get("entry_price", c.get("ltp", 0.0)))
                    t1 = float(c.get("t1", entry * (1.25 if is_btst else 1.12)))
                    t2 = float(c.get("t2", entry * (1.50 if is_btst else 1.20)))
                    sl = float(c.get("powerful_sl", c.get("sl", entry * (0.85 if is_btst else 0.88))))
                    lots = int(c.get("recommended_qty", 1))
                    lot_sz = int(c.get("lot_size", 1))
                    tot_qty = lots * lot_sz
                    cap = float(c.get("capital_needed", entry * tot_qty))

                    actual_exit = entry
                    actual_pnl = 0.0
                    actual_pnl_pct = 0.0
                    status_note = "OPEN"

                    # 1. Check Intraday State for Verified Execution (Priority 1)
                    matched_trade = None
                    if not is_btst:
                        # Exact match
                        if opt_sym in intraday_state:
                            t = intraday_state[opt_sym]
                            if t.get("trade_date") == date_digits:
                                matched_trade = t
                        else:
                            # Prefix or key match
                            for k, t in intraday_state.items():
                                if (k == opt_sym or k.endswith(f":{opt_sym}")) and t.get("trade_date") == date_digits:
                                    matched_trade = t
                                    break

                    if matched_trade:
                        actual_exit = float(matched_trade.get("close_price", entry))
                        actual_pnl = float(matched_trade.get("pnl", 0.0))
                        actual_pnl_pct = float(matched_trade.get("pnl_pct", 0.0))
                        reason = matched_trade.get("close_reason", "")
                        if reason == "T2_HIT": status_note = "TARGET 2 HIT 🔥"
                        elif reason == "T1_HIT": status_note = "TARGET 1 HIT 🎯"
                        elif reason == "SL_HIT": status_note = "SL HIT 🛑"
                        elif "EOD" in reason:
                            status_note = "EOD CLOSED (PROFIT) 📈" if actual_pnl > 0 else ("EOD CLOSED (LOSS) 📉" if actual_pnl < 0 else "EOD CLOSED (FLAT)")
                        else: status_note = reason or "CLOSED"

                        # Use exact start/end times from state
                        if matched_trade.get("signal_time"):
                            try:
                                st = datetime.fromisoformat(str(matched_trade["signal_time"]).replace("Z", "+00:00"))
                                start_time_str = st.strftime('%Y-%m-%d %I:%M %p')
                            except: pass
                        if matched_trade.get("close_time"):
                            try:
                                ct = datetime.fromisoformat(str(matched_trade["close_time"]).replace("Z", "+00:00"))
                                end_time_str = ct.strftime('%Y-%m-%d %I:%M %p')
                            except: pass

                    # 2. Historical Candle Evaluation for BTST or missing Intraday (Priority 2)
                    elif kite is not None:
                        tok = token_map.get(opt_sym)
                        if tok:
                            try:
                                import time as time_pkg
                                time_pkg.sleep(0.35) # Rate limit protection

                                if is_btst:
                                    # BTST Exit Window: 09:15 to 11:30 AM on next trading day
                                    # already calculated next_day
                                    eval_start = datetime.combine(next_day.date(), datetime.min.time()).replace(hour=9, minute=15)
                                    eval_end = datetime.combine(next_day.date(), datetime.min.time()).replace(hour=11, minute=30)
                                    candles = kite.historical_data(tok, eval_start, eval_end, "5minute")
                                    if candles:
                                        for cd in candles:
                                            h, l = cd["high"], cd["low"]
                                            if h >= t2:
                                                actual_exit, status_note = t2, "TARGET 2 HIT 🔥"
                                                break
                                            elif h >= t1 and status_note != "TARGET 2 HIT 🔥":
                                                actual_exit, status_note = t1, "TARGET 1 HIT 🎯"
                                            elif l <= sl:
                                                actual_exit, status_note = sl, "SL HIT 🛑"
                                                break
                                        if status_note == "OPEN":
                                            actual_exit = candles[-1]["close"]
                                            status_note = "11:30 AM EXIT (PROFIT) 📈" if actual_exit >= entry else "11:30 AM EXIT (LOSS) 📉"
                                else:
                                    # Intraday missing from state: evaluate day candles
                                    eval_start = datetime.combine(mtime.date(), datetime.min.time()).replace(hour=9, minute=50)
                                    eval_end = datetime.combine(mtime.date(), datetime.min.time()).replace(hour=15, minute=25)
                                    candles = kite.historical_data(tok, eval_start, eval_end, "5minute")
                                    if candles:
                                        for cd in candles:
                                            h, l = cd["high"], cd["low"]
                                            if h >= t2:
                                                actual_exit, status_note = t2, "TARGET 2 HIT 🔥"
                                                break
                                            elif h >= t1 and status_note != "TARGET 2 HIT 🔥":
                                                actual_exit, status_note = t1, "TARGET 1 HIT 🎯"
                                            elif l <= sl:
                                                actual_exit, status_note = sl, "SL HIT 🛑"
                                                break
                                        if status_note == "OPEN":
                                            actual_exit = candles[-1]["close"]
                                            status_note = "3:25 PM EXIT (PROFIT) 📈" if actual_exit >= entry else "3:25 PM EXIT (LOSS) 📉"

                                actual_pnl = round((actual_exit - entry) * tot_qty, 2)
                                actual_pnl_pct = round(((actual_exit - entry) / entry * 100) if entry else 0.0, 2)
                            except Exception:
                                pass

                    # 3. Fallback Pricing Model (Priority 3)
                    if status_note == "OPEN" or actual_exit == entry:
                        if not is_btst:
                            # Conservative intraday fallback
                            actual_exit = entry
                            actual_pnl = 0.0
                            status_note = "UNOBSERVED (FLAT)"
                        else:
                            # BTST fallback
                            actual_exit = entry
                            actual_pnl = 0.0
                            status_note = "AWAITING EXIT WINDOW"

                    if actual_pnl >= 0:
                        total_wins += 1

                    total_capital += cap
                    total_pnl += actual_pnl

                    opt_display = format_contract_display(c)
                    all_signals.append({
                        "Trade Start Time": start_time_str,
                        "Trade End Time": end_time_str,
                        "Strategy": strategy,
                        "Symbol": symbol,
                        "Contract": opt_display,
                        "Type": opt_type,
                        "Strike": c.get("strike", ""),
                        "Signal Entry (₹)": entry,
                        "Powerful SL (₹)": sl,
                        "Target 1 (₹)": t1,
                        "Target 2 (₹)": t2,
                        "Lots": lots,
                        "Lot Size": lot_sz,
                        "Capital Needed (₹)": cap,
                        "Actual Exit (₹)": actual_exit,
                        "Actual P&L (₹)": actual_pnl,
                        "Return (%)": actual_pnl_pct,
                        "Audit Status": status_note,
                        "Score": c.get("score", 70),
                    })
        except Exception:
            continue

    if not all_signals:
        print("No signals found in logs for the past 7 days.")
        return

    df = pd.DataFrame(all_signals)
    df = df.sort_values(by="Trade Start Time", ascending=False)

    output_file = f"Weekly_Trade_Audit_{datetime.now().strftime('%Y-%m-%d')}.xlsx"
    df.to_excel(output_file, index=False, sheet_name='Weekly Signal Audit')
    print(f"\nCreated Pre-Populated Weekly Audit Tracker: {output_file}")

    # Deliver summary and Excel workbook to Telegram & Google Drive
    try:
        from dotenv import load_dotenv
        import requests

        load_dotenv()
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = os.getenv("TELEGRAM_CHAT_ID")

        if bot_token and chat_id:
            print("Dispatching Weekly Audit Report & Excel file to Telegram...")

            win_rate = (total_wins / total_signals * 100) if total_signals else 0.0
            pnl_sign = "+" if total_pnl >= 0 else ""
            ret_pct = (total_pnl / total_capital * 100) if total_capital else 0.0

            # 1. Weekly Text Summary Card
            summary_msg = (
                f"📊 <b>WEEKLY OPTIONS & BTST PERFORMANCE AUDIT</b>\n"
                f"{DIVIDER}\n"
                f"📅 <b>Week Ending:</b>  <code>{datetime.now().strftime('%d-%b-%Y')}</code>\n"
                f"📊 <b>Unique Setups:</b><code>{total_signals} Setups (Deduplicated)</code>\n"
                f"🎯 <b>Win Rate:</b>      <b>{win_rate:.1f}%</b> ({total_wins} Wins / {total_signals - total_wins} Losses)\n"
                f"💵 <b>Total Capital:</b> <code>₹{total_capital:,.0f}</code>\n"
                f"💰 <b>NET REALIZED P&L:</b> <b>{pnl_sign}₹{total_pnl:,.2f}</b> (<b>{ret_pct:+.1f}%</b>)\n"
                f"{DIVIDER}\n"
                f"📁 <i>Full trade-by-trade Excel audit attached below & uploaded to Google Drive.</i>"
            )
            requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": summary_msg, "parse_mode": "HTML"},
                timeout=15
            )

            # 2. Document Attachment
            url = f"https://api.telegram.org/bot{bot_token}/sendDocument"
            with open(output_file, "rb") as f:
                files = {"document": (output_file, f)}
                data = {
                    "chat_id": chat_id,
                    "caption": f"📊 <b>Weekly_Trade_Audit_{datetime.now().strftime('%Y-%m-%d')}.xlsx</b>",
                    "parse_mode": "HTML"
                }
                response = requests.post(url, data=data, files=files, timeout=30)
                if response.status_code == 200:
                    print("Successfully delivered document to Telegram!")
                else:
                    print(f"Failed to send document to Telegram: {response.text}")

        # ----------- GOOGLE DRIVE UPLOAD LOGIC -----------
        upload_to_google_drive(output_file)

    except Exception as e:
        print(f"Uploads failed: {e}")

if __name__ == "__main__":
    generate_weekly_audit_excel()

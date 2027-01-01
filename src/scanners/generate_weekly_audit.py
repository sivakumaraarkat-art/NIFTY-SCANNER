"""
generate_weekly_audit.py
═════════════════════════════════════════════════════════════════
Weekly Trade Audit & P&L Report Generator
  • Aggregates all Intraday & BTST Option trade signals from the past 7 days.
  • Grades them with the live rules, after charges (same code as the Saturday backtest).
  • BTST exits use the next trading day, holidays included; trades without a result are
    listed as pending and never counted as wins.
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
if str(ROOT / "src" / "scanners") not in sys.path:      # the scanners import each other by bare name
    sys.path.append(str(ROOT / "src" / "scanners"))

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


NOT_YET = "PENDING (next session not traded yet)"
NO_DATA = "NOT GRADED (no price data)"


def next_trading_day(day):
    from src.scanners.nse_holidays import load_nse_holidays
    holidays = load_nse_holidays()
    day += timedelta(days=1)
    while day.weekday() >= 5 or day in holidays:
        day += timedelta(days=1)
    return day


def _row(strategy, day, c, trade, status=None):
    """One workbook line. `trade` is None while there is no result: P&L stays empty, never 0."""
    c, t = c or {}, trade or {}
    entry = float(t.get("entry_price") or c.get("entry_price") or c.get("ltp") or 0)
    lots, lot_size = int(c.get("lots") or c.get("recommended_qty") or 1), int(c.get("lot_size") or 1)
    return {
        "Trade Date": day.isoformat(), "Entry Time": t.get("entry_time"), "Exit Time": t.get("exit_time"),
        "Strategy": strategy, "Symbol": c.get("symbol") or t.get("symbol"),
        "Contract": format_contract_display({**t, **c}), "Type": c.get("option_type") or t.get("option_type"),
        "Strike": c.get("strike"), "Signal Entry (₹)": entry,
        "Stop (₹)": c.get("stop_loss", c.get("powerful_sl", c.get("sl"))),
        "Target 1 (₹)": c.get("t1"), "Target 2 (₹)": c.get("t2"), "Lots": lots, "Lot Size": lot_size,
        "Capital Needed (₹)": round(float(t.get("capital_needed") or c.get("capital") or entry * lots * lot_size), 2),
        "Actual Exit (₹)": t.get("exit_price"), "Gross P&L (₹)": t.get("gross_pnl"), "Charges (₹)": t.get("charges"),
        "Net P&L (₹)": t.get("pnl"), "Return (%)": t.get("pnl_pct"),
        "Audit Status": status or t.get("exit_reason"), "Score": c.get("score", t.get("score")),
    }


def _intraday_rows(engine, kite, day):
    """Alerts sent that day, as closed by the live monitor; the ones it missed are replayed with the same rules."""
    key = day.strftime("%Y%m%d")
    signals = engine.load_signals(key)
    if not signals:
        return []
    from src.scanners.intraday_trade_monitor import load_state, set_trade_pnl
    done = {}
    for t in load_state()["trades"].values():
        if t.get("trade_date") == key and t.get("status") == "CLOSED" and t.get("close_price"):
            t = dict(t)
            set_trade_pnl(t, float(t["close_price"]))
            done[t["option_symbol"]] = {
                "entry_price": t["entry_price"], "exit_price": t["close_price"], "exit_reason": t.get("close_reason"),
                "entry_time": str(t.get("signal_time"))[11:16], "exit_time": str(t.get("close_time"))[11:16],
                "gross_pnl": round(t["pnl"], 2), "charges": t["charges"], "pnl": round(t["net_pnl"], 2),
                "pnl_pct": round(t["pnl_pct"], 2)}
    if kite is not None and any(s not in done for s in signals):
        replay = {t["tradingsymbol"]: t for t in engine.simulate_intraday_day(kite, datetime.combine(day, datetime.min.time()))}
        done = {**replay, **done}
    return [_row("INTRADAY OPTIONS", day, c, done.get(s), None if s in done else NO_DATA) for s, c in signals.items()]


def _btst_rows(engine, kite, instruments, day, today):
    """The batch actually sent, graded with the live exits (stocks at the 09:15 open of the next trading day)."""
    path = engine.SIGNAL_LOG_DIR / f"btst_alert_batch_{day:%Y%m%d}.json"
    try:
        sent = json.loads(path.read_text(encoding="utf-8")).get("selected_candidates", []) if path.exists() else []
    except (OSError, ValueError):
        return []
    pending = next_trading_day(day) > today
    done = {}
    if sent and kite is not None and not pending:
        done = {t["tradingsymbol"]: t for t in engine.simulate_btst_day(kite, instruments, datetime.combine(day, datetime.min.time()))}
    return [_row("BTST OPTIONS", day, c, done.get(c.get("option_symbol")),
                 None if c.get("option_symbol") in done else NOT_YET if pending else NO_DATA) for c in sent]


def _hero_zero_rows(engine, day):
    """Results already graded by the 15:50 Hero-Zero summary."""
    from src.scanners import strategy_rules as rules
    rows, seen = [], set()
    for path in sorted(engine.SIGNAL_LOG_DIR.glob(f"hero_zero_summary_*{day:%Y%m%d}*.json")):
        try:
            evaluations = json.loads(path.read_text(encoding="utf-8")).get("evaluations", [])
        except (OSError, ValueError):
            continue
        for e in evaluations:
            ident = (e.get("option_symbol"), e.get("source"), e.get("alert_time"), e.get("fill_time"))
            if ident in seen:
                continue
            seen.add(ident)
            strategy = "HERO-ZERO " + ("(REAL TRADE)" if e.get("source") == "LIVE" else "(PAPER)")
            if e.get("no_data") or e.get("pnl") is None:
                rows.append(_row(strategy, day, e, None, NO_DATA))
                continue
            qty, entry, gross = int(e.get("total_shares") or 0), float(e["entry_price"]), float(e["pnl"])
            exit_price = e.get("exit_price") or (round(max(entry + gross / qty, 0), 2) if qty else None)
            charges = e.get("charges")
            if charges is None:
                charges = rules.option_round_trip_charges(entry, float(exit_price or 0), qty,
                                                          rules.exchange_for_symbol(e.get("option_symbol", "")))
            rows.append(_row(strategy, day, e, {
                "entry_price": entry, "exit_price": exit_price, "entry_time": e.get("fill_time") or e.get("alert_time"),
                "gross_pnl": gross, "charges": charges, "pnl": round(gross - charges, 2), "pnl_pct": e.get("pnl_pct"),
                "exit_reason": e.get("outcome"), "capital_needed": e.get("capital")}))
    return rows


def collect_rows(kite, instruments, today):
    """Alerts of the last 7 days. BTST counts in the week it is SOLD, so a batch held over a weekend or
    holiday is graded once, in the next report, instead of never."""
    from src.scanners import weekend_backtest_engine as engine
    start, rows = today - timedelta(days=6), []
    for back in range(14, -1, -1):
        day = today - timedelta(days=back)
        if day >= start:
            rows += _intraday_rows(engine, kite, day) + _hero_zero_rows(engine, day)
        if next_trading_day(day) >= start:
            rows += _btst_rows(engine, kite, instruments, day, today)
    return rows


def summarize(rows):
    graded = [r for r in rows if r["Net P&L (₹)"] is not None]
    return {"signals": len(rows), "graded": len(graded), "ungraded": len(rows) - len(graded),
            "wins": sum(r["Net P&L (₹)"] > 0 for r in graded), "net": sum(r["Net P&L (₹)"] for r in graded),
            "capital": sum(r["Capital Needed (₹)"] for r in graded)}


GROUPS = (("Intraday options", "INTRADAY"), ("BTST", "BTST"),
          ("Hero-Zero paper", "HERO-ZERO (PAPER)"), ("Hero-Zero real", "HERO-ZERO (REAL"))


def render_summary(rows, saved_to_drive, today):
    """Telegram text. The main figures are options and BTST only; Hero-Zero has its own lines."""
    from telegram_alerts import tg_ui as ui
    s = summarize([r for r in rows if not r["Strategy"].startswith("HERO-ZERO")])
    win_rate = (s["wins"] / s["graded"] * 100) if s["graded"] else 0.0
    ret_pct = (s["net"] / s["capital"] * 100) if s["capital"] else 0.0
    split = []
    for label, prefix in GROUPS:
        g = summarize([r for r in rows if r["Strategy"].startswith(prefix)])
        if g["signals"]:
            result = f"{ui.rupees(g['net'], 0, signed=True)}  {g['wins']}W / {g['graded'] - g['wins']}L" if g["graded"] else "no result yet"
            split.append((label, result))
    drive = "also saved to Google Drive" if saved_to_drive else "NOT saved to Google Drive (upload failed)"
    return ui.join(
        ui.header(ui.tone(s["net"]), "Weekly options & BTST audit", f"week ending {today:%d %b %Y}"),
        ui.RULE,
        ui.kv([("Net P&L, options + BTST", f"{ui.rupees(s['net'], 0, signed=True)}  {ret_pct:+.1f}%"),
               ("Setups", f"{s['signals']}  ({s['ungraded']} not graded yet)" if s["ungraded"] else str(s["signals"])),
               ("Win rate", f"{win_rate:.0f}%  {s['wins']}W / {s['graded'] - s['wins']}L"),
               ("Capital", ui.rupees(s["capital"], 0))]),
        ui.RULE,
        ui.kv(split),
        ui.note("After charges. Hero-Zero is not in the net P&L above. Trades without a result yet are listed but "
                f"not counted. Trade-by-trade workbook attached; {drive}."),
        ui.footer("paper, except Hero-Zero real"))


def generate_weekly_audit_excel():
    kite = get_kite_client()
    instruments = get_nfo_instruments(kite) if kite else []
    all_signals = collect_rows(kite, instruments, datetime.now().date())
    if not all_signals:
        print("No signals found in logs for the past 7 days.")
        return
    df = pd.DataFrame(all_signals)
    df = df.sort_values(by=["Trade Date", "Entry Time"], ascending=False)

    output_file = f"Weekly_Trade_Audit_{datetime.now().strftime('%Y-%m-%d')}.xlsx"
    df.to_excel(output_file, index=False, sheet_name='Weekly Signal Audit')
    print(f"\nCreated Pre-Populated Weekly Audit Tracker: {output_file}")

    # Google Drive first, so the Telegram text can say whether the upload really worked.
    try:
        saved_to_drive = upload_to_google_drive(output_file)
    except Exception as e:
        print(f"Google Drive upload failed: {e}")
        saved_to_drive = False

    try:
        from dotenv import load_dotenv

        load_dotenv()
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = os.getenv("TELEGRAM_CHAT_ID")

        if bot_token and chat_id:
            print("Dispatching Weekly Audit Report & Excel file to Telegram...")

            from telegram_alerts import tg_ui as ui
            summary_msg = render_summary(all_signals, saved_to_drive, datetime.now())
            if ui.send(bot_token, chat_id, summary_msg) and ui.send_document(
                    bot_token, chat_id, output_file,
                    f"📊 Weekly trade audit · {datetime.now().strftime('%d %b %Y')}"):
                print("Successfully delivered document to Telegram!")
            else:
                print("Telegram delivery incomplete (see warning above).")

    except Exception as e:
        print(f"Telegram delivery failed: {e}")

if __name__ == "__main__":
    generate_weekly_audit_excel()

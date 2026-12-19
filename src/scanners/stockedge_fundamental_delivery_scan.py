"""
stockedge_fundamental_delivery_scan.py
=======================================
Attempts to scan NSE stocks for fundamentals & delivery data via StockEdge public endpoints,
with fallback to Zerodha Kite API for price/volume data.

IMPORTANT LIMITATIONS:
- StockEdge does NOT provide an official public Python API for full fundamental/delivery scans.
- Public StockEdge endpoints exist only for limited data (e.g., commodities like crude oil).
- Full fundamental (P/E, ROE, debt) and delivery % data requires:
  a) Manual export from StockEdge app/website (CSV/Excel), OR
  b) StockEdge's paid API (not publicly documented)
- This script attempts public endpoints first, then falls back to Zerodha Kite for price/volume.
- It also accepts manual StockEdge CSV exports for delivery data merging.

Usage:
    python src/scanners/stockedge_fundamental_delivery_scan.py --scan
    python src/scanners/stockedge_fundamental_delivery_scan.py --merge-delivery path/to/stockedge_export.csv
"""

import sys
import os
import json
import csv
import time
import argparse
import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[2]
load_dotenv_path = ROOT / ".env"

try:
    from dotenv import load_dotenv
    load_dotenv(load_dotenv_path)
except ImportError:
    pass


def fetch_json(url: str, timeout: int = 10) -> Optional[dict]:
    """Fetch JSON from a URL, returning None on failure."""
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


# ── STOCKEDGE PUBLIC ENDPOINTS (LIMITED) ──
# StockEdge exposes only a few public endpoints without authentication.
# Full stock fundamental/delivery scans require StockEdge subscription API access.
STOCKEDGE_PUBLIC_ENDPOINTS = {
    "crude_oil": "https://web.stockedge.com/api/v1/commodities/crude-oil",
    "blog_feed": "https://blog.stockedge.com/feed/",
}


def try_stockedge_public_endpoints() -> dict:
    """
    Attempt to fetch data from publicly available StockEdge endpoints.
    Returns whatever is available (mostly commodities/blogs, not stock fundamentals).
    """
    results = {}
    for name, url in STOCKEDGE_PUBLIC_ENDPOINTS.items():
        data = fetch_json(url)
        if data:
            results[name] = data
        else:
            results[name] = None
    return results


# ── ZERODHA KITE FALLBACK ──
def get_kite_client():
    """Get authenticated Zerodha Kite client (reuses project's existing client logic)."""
    from src.scanners.run_weekly_10pct_breakout_scan import get_kite_client as _get
    return _get()


def load_universe_symbols() -> List[str]:
    """Load NSE stock symbols from trader-in/universe.txt (~2,420 entries)."""
    universe_path = ROOT / "trader-in" / "universe.txt"
    if universe_path.exists():
        symbols = []
        for line in universe_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or ":" in line:
                continue
            symbol = line.split("|")[0].strip().upper()
            if symbol:
                symbols.append(symbol)
        seen = set()
        deduped = []
        for s in symbols:
            if s not in seen:
                seen.add(s)
                deduped.append(s)
        return deduped
    # Fallback: Nifty 500
    nifty500_path = ROOT / "nifty500_symbols.txt"
    if nifty500_path.exists():
        return [line.strip().upper() for line in nifty500_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return []


def fetch_zerodha_price_volume(kite, symbols: List[str]) -> Dict[str, dict]:
    """
    Fetch live price & volume for symbols via Zerodha Kite.
    Note: Zerodha provides traded volume, NOT delivery %.
    """
    results = {}
    tradingsymbols = [f"NSE:{s}" for s in symbols]
    batch_size = 200
    for i in range(0, len(tradingsymbols), batch_size):
        batch = tradingsymbols[i:i + batch_size]
        try:
            q = kite.quote(batch)
            for sym, d in q.items():
                clean = sym.replace("NSE:", "")
                results[clean] = {
                    "ltp": d.get("last_price", 0),
                    "volume": d.get("volume", 0),
                    "ohlc": d.get("ohlc", {}),
                    "source": "zerodha_live",
                }
        except Exception as e:
            print(f"Quote batch error at {i}: {e}")
        time.sleep(0.1)
    return results


def fetch_zerodha_historical(kite, symbol: str, token: int, days: int = 30) -> List[dict]:
    """Fetch last N days of daily candles for a symbol."""
    to_date = datetime.date.today()
    from_date = to_date - datetime.timedelta(days=days + 10)
    try:
        return kite.historical_data(token, from_date, to_date, "day")
    except Exception:
        return []


def merge_stockedge_csv_export(csv_path: str) -> Dict[str, dict]:
    """
    Merge delivery & fundamental data from a manual StockEdge CSV/Excel export.
    Expected columns (adjust as needed based on your export):
      symbol, delivery_pct, pe_ratio, roe, roe_pct, debt_to_equity, delivery_qty, total_qty, market_cap
    """
    path = Path(csv_path)
    if not path.exists():
        print(f"❌ File not found: {csv_path}")
        return {}

    data = {}
    try:
        with open(path, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                sym = row.get("symbol", "").strip().upper()
                if not sym:
                    continue
                data[sym] = {
                    "delivery_pe": row.get("delivery_pe", ""),
                    "pe_ratio": row.get("pe_ratio", ""),
                    "roe": row.get("roe", row.get("roe_pct", "")),
                    "roe_pct": row.get("roe_pct", ""),
                    "debt_to_equity": row.get("debt_to_equity", ""),
                    "market_cap": row.get("market_cap", ""),
                    "delivery_qty": row.get("delivery_qty", ""),
                    "total_qty": row.get("total_qty", ""),
                    "delivery_pct": row.get("delivery_pct", ""),
                    "source": "stockedge_csv_export",
                }
    except Exception as e:
        print(f"❌ Error reading CSV: {e}")
    return data


def run_scan(merge_csv: Optional[str] = None):
    print("=" * 70)
    print("📊 STOCKEDGE FUNDAMENTAL & DELIVERY SCANNER (NSE Universe)")
    print("=" * 70)

    # 1. Try StockEdge public endpoints
    print("\n[1/4] Checking StockEdge public endpoints...")
    se_data = try_stockedge_public_endpoints()
    for name, data in se_data.items():
        if data:
            print(f"  ✓ {name}: data received")
        else:
            print(f"  ✗ {name}: no data / endpoint not accessible")

    # 2. Load universe
    print("\n[2/4] Loading NSE universe...")
    symbols = load_universe_symbols()
    print(f"  Loaded {len(symbols)} symbols.")

    # 3. Fetch price/volume via Zerodha fallback
    print("\n[3/4] Fetching live price & volume via Zerodha Kite...")
    try:
        kite = get_kite_client()
        print("  ✓ Connected to Zerodha Kite API.")
    except Exception as e:
        print(f"  ✗ Zerodha connection failed: {e}")
        return

    price_data = fetch_zerodha_price_volume(kite, symbols)
    print(f"  Received quotes for {len(price_data)} symbols.")

    # 4. Merge manual StockEdge CSV export (if provided)
    se_fundamental = {}
    if merge_csv:
        print(f"\n[4/4] Merging StockEdge CSV export: {merge_csv}")
        se_fundamental = merge_stockedge_csv_export(merge_csv)
        print(f"  Merged {len(se_fundamental)} symbols from StockEdge export.")
    else:
        print("\n[4/4] No StockEdge CSV export provided. Skipping fundamental/delivery merge.")
        print("      To add StockEdge delivery/fundamental data, export from StockEdge app and pass:")
        print("      --merge-delivery path/to/your_export.csv")

    # ── Display combined results & Top Gainers/Losers ──
    print("\n" + "=" * 70)
    print("📈 MARKET PERFORMANCE: TOP 10 GAINERS & LOSERS (NSE Universe)")
    print("=" * 70)

    # Calculate % change for all symbols with valid previous close
    perf_list = []
    for sym, pdata in price_data.items():
        ltp = pdata.get("ltp", 0)
        ohlc = pdata.get("ohlc", {})
        prev_close = ohlc.get("close", 0)
        vol = pdata.get("volume", 0)
        if prev_close and prev_close > 0 and ltp > 0:
            pct = ((ltp - prev_close) / prev_close) * 100
            perf_list.append((sym, ltp, prev_close, pct, vol))

    # Sort by percentage change descending
    perf_list.sort(key=lambda x: x[3], reverse=True)

    print("\n🚀 TOP 10 GAINERS:")
    for sym, ltp, prev_close, pct, vol in perf_list[:10]:
        print(f"  🟢 {sym:<12} | LTP: ₹{ltp:<8.2f} | Change: +{pct:.2f}% | Vol: {vol:>10,}")

    print("\n🔻 TOP 10 LOSERS:")
    for sym, ltp, prev_close, pct, vol in perf_list[-10:]:
        print(f"  🔴 {sym:<12} | LTP: ₹{ltp:<8.2f} | Change: {pct:.2f}% | Vol: {vol:>10,}")

    # First, display any symbols that have StockEdge fundamental data merged
    if se_fundamental:
        print("\n" + "=" * 70)
        print("🌟 MERGED PORTFOLIO / WATCHLIST STOCKS (Fundamentals + Live Price):")
        print("=" * 70)
        for sym in sorted(se_fundamental.keys()):
            if sym in price_data:
                pdata = price_data[sym]
                se_info = se_fundamental[sym]
                ltp = pdata.get("ltp", 0)
                vol = pdata.get("volume", 0)
                ohlc = pdata.get("ohlc", {})
                prev_close = ohlc.get("close", ltp)
                pct = ((ltp - prev_close) / prev_close) * 100 if prev_close else 0
                rev_g = se_info.get("revenue_growth_3y_pct", "N/A")
                roe = se_info.get("roe_pct", "N/A")
                de = se_info.get("debt_to_equity", "N/A")
                print(f"  📌 {sym:<12} | LTP: ₹{ltp:<8.2f} ({pct:+.2f}%) | Vol: {vol:>10,} | ROE: {roe} | Debt/Eq: {de}")

    print("\n" + "=" * 70)
    print("⚠️  NOTE: Delivery % and fundamentals require StockEdge subscription API access")
    print("       or manual CSV export from StockEdge app. Zerodha provides price/volume only.")
    print("=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Scan stocks for fundamentals & deliveries (StockEdge + Zerodha fallback)")
    parser.add_argument("--scan", action="store_true", help="Run the combined scan")
    parser.add_argument("--merge-delivery", type=str, default=None, help="Path to StockEdge CSV/Excel export with delivery & fundamental data")
    args = parser.parse_args()

    if args.scan or args.merge_delivery or not any([args.scan, args.merge_delivery]):
        run_scan(merge_csv=args.merge_delivery)


if __name__ == "__main__":
    main()

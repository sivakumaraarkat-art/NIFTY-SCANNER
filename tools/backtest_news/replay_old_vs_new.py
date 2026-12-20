"""Replay last week's stored headlines through old and new news-scanner code; grade direction on Kite."""
import sys, json, glob, importlib.util
from datetime import datetime, timedelta, timezone
sys.path.insert(0, ".")
def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
old = load("/tmp/news_old.py", "news_old"); new = load("src/scanners/news_scanner_with_twitter.py", "news_new")
IST = timezone(timedelta(hours=5, minutes=30))
heads = {}
for f in sorted(glob.glob("logs/news_scan_twitter_*.json")):
    for sym, d in json.load(open(f))["data"].items():
        for a in d["articles"]:
            heads.setdefault(a["title"], a["published"])
print("unique stored headlines:", len(heads))
def calls(m, t):
    return {s: m.symbol_sentiment(t, s) for s in m.match_symbols(t)}
changed = []; o_dir = n_dir = 0; rows = []
for t, pub in heads.items():
    o, nw = calls(old, t), calls(new, t)
    o_dir += sum(v != "neutral" for v in o.values()); n_dir += sum(v != "neutral" for v in nw.values())
    if o != nw:
        changed.append((t, o, nw))
    for s, v in nw.items():
        if v != "neutral":
            rows.append((s, v, pub, t, o.get(s)))
print(f"directional calls old {o_dir} -> new {n_dir}; headlines whose result changed: {len(changed)}")
for t, o, nw in changed:
    print(" -", t[:105], "\n     old", o, "\n     new", nw)
from src.scanners.options_data_provider import get_kite_client
k = get_kite_client(); tok = {i["tradingsymbol"]: i["instrument_token"] for i in k.instruments("NSE")}
print("\n== new-code directional calls graded: move from headline time to that session's close (or next session) ==")
right = tot = 0; right_new_only = tot_new_only = 0
for s, v, pub, t, ov in sorted(rows, key=lambda r: r[2]):
    p = datetime.fromisoformat(pub).astimezone(IST)
    if s not in tok: print("no token", s); continue
    c = k.historical_data(tok[s], p - timedelta(days=1), p + timedelta(days=4), "minute")
    c = [r for r in c if r["date"] >= p]
    if not c: continue
    p0 = c[0]["open"]; d0 = c[0]["date"].date()
    day = [r for r in c if r["date"].date() == d0]; pc = day[-1]["close"]
    mv = (pc - p0) / p0 * 100 * (1 if v == "bullish" else -1)
    tot += 1; right += mv > 0
    if ov in (None, "neutral"): tot_new_only += 1; right_new_only += mv > 0
    print(f"{p:%d-%b %H:%M} {s:11} {v:8} {'NEW ' if ov in (None,'neutral') else 'same'} move {mv:+5.2f}% | {t[:80]}")
print(f"\nright side by close: all new calls {right}/{tot}; calls the old code missed {right_new_only}/{tot_new_only}")

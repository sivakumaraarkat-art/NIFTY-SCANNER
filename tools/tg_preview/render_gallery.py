"""Render captured Telegram messages (sandbox capture JSON files) as phone-sized Telegram chat pages.

Usage:
    python tools/tg_preview/render_gallery.py CAPTURE_DIR OUT_DIR [--light]

Writes one HTML page per alert type (OUT_DIR/<label>.html) and an index.html with all of them.
Telegram's HTML subset is honoured: b/strong, i/em, u, s, code, pre, a, blockquote, tg-spoiler.
Newlines become line breaks outside <pre>, as in the Telegram app.
"""
from __future__ import annotations

import html
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

ALLOWED = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a", "blockquote", "tg-spoiler"}

CSS = """
body{margin:0;background:%(bg)s;font-family:-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;}
.phone{width:400px;margin:0 auto;padding:12px 8px 24px;}
.title{color:%(muted)s;font-size:12px;text-align:center;margin:10px 0 6px;}
.bubble{background:%(bubble)s;color:%(fg)s;border-radius:12px;padding:7px 10px 18px;margin:6px 0;font-size:15px;
  line-height:1.35;position:relative;max-width:360px;word-wrap:break-word;box-shadow:0 1px 1px rgba(0,0,0,.25);}
.bubble .t{position:absolute;right:9px;bottom:3px;font-size:11px;color:%(muted)s;}
.bubble pre,.bubble code{font-family:"Roboto Mono",Consolas,Menlo,monospace;font-size:13.5px;}
.bubble pre{background:%(pre)s;border-radius:6px;padding:6px 8px;margin:4px 0;white-space:pre;overflow-x:auto;}
.bubble code{background:%(pre)s;border-radius:4px;padding:0 3px;color:%(code)s;}
.bubble pre code{background:none;padding:0;}
.bubble blockquote{border-left:3px solid %(accent)s;margin:4px 0;padding:2px 8px;background:%(quote)s;border-radius:4px;}
.bubble a{color:%(accent)s;text-decoration:none;}
.doc{color:%(accent)s;font-weight:600;}
.len{color:%(muted)s;font-size:11px;}
h2{color:%(fg)s;font-size:15px;margin:22px 0 2px;text-align:center;}
"""
DARK = dict(bg="#0e1621", bubble="#182533", fg="#f5f5f5", muted="#6d7f8f", pre="#0f1a26", code="#e7a86b",
            accent="#6ab3f3", quote="#1d2f40")
LIGHT = dict(bg="#c8d7a7", bubble="#ffffff", fg="#000000", muted="#8a9aa9", pre="#f1f3f5", code="#b4361a",
             accent="#168acd", quote="#e9f3fb")


def tg_html_to_web(text: str) -> str:
    """Telegram HTML -> browser HTML. Unknown tags are shown escaped, as Telegram would reject/strip them."""
    out, pos, in_pre = [], 0, 0
    for m in re.finditer(r"<(/?)([a-zA-Z-]+)([^>]*)>", text):
        chunk = text[pos:m.start()]
        out.append(chunk if in_pre else chunk.replace("\n", "<br>"))
        closing, tag, attrs = m.group(1), m.group(2).lower(), m.group(3)
        if tag in ALLOWED:
            if tag == "pre":
                in_pre += -1 if closing else 1
            if tag == "tg-spoiler":
                tag = "span"
            out.append(f"<{closing}{tag}{attrs if not closing else ''}>")
        else:
            out.append(html.escape(m.group(0)))
        pos = m.end()
    tail = text[pos:]
    out.append(tail if in_pre else tail.replace("\n", "<br>"))
    return "".join(out)


def load(capture_dir: Path) -> "OrderedDict[str, list]":
    groups: "OrderedDict[str, list]" = OrderedDict()
    for f in sorted(capture_dir.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        groups.setdefault(d["label"], []).append(d)
    return groups


def bubble(msg: dict) -> str:
    p = msg["payload"]
    if msg["method"] == "sendDocument":
        body = f'<span class="doc">📎 document</span><br>{tg_html_to_web(p.get("caption", ""))}'
        n = len(p.get("caption", ""))
    else:
        txt = p.get("text", p.get("raw", ""))
        n = len(txt)
        body = tg_html_to_web(txt) if p.get("parse_mode", "").upper() == "HTML" else html.escape(txt).replace("\n", "<br>")
    return f'<div class="bubble">{body}<span class="t">{n} chars</span></div>'


def page(title: str, sections: list, theme: dict) -> str:
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{CSS % theme}</style></head><body><div class='phone'>{''.join(sections)}</div></body></html>")


def main():
    cap, out = Path(sys.argv[1]), Path(sys.argv[2])
    theme = LIGHT if "--light" in sys.argv else DARK
    out.mkdir(parents=True, exist_ok=True)
    groups = load(cap)
    allsec = []
    for label, msgs in groups.items():
        sec = [f"<h2>{html.escape(label)}</h2><div class='title'>{len(msgs)} message(s)</div>"] + [bubble(m) for m in msgs]
        (out / f"{label}.html").write_text(page(label, sec, theme), encoding="utf-8")
        allsec += sec
    (out / "index.html").write_text(page("All Telegram alerts", allsec, theme), encoding="utf-8")
    for label, msgs in groups.items():
        print(f"{label:<22} {len(msgs):>3} msg  {sum(len(m['payload'].get('text', m['payload'].get('caption', ''))) for m in msgs):>6} chars")


if __name__ == "__main__":
    main()

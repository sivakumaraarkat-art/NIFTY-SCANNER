#!/usr/bin/env python3
"""One-shot Kite session check used by nifty_supervisor.py.

Resolves the API key and access token exactly the way the engine does, makes
one market-data call, and prints a single JSON line:

    {"status": "ok" | "no_api_key" | "no_token" | "token_invalid"
               | "network" | "error", "detail": "..."}

No credential value is ever printed.
"""
import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "scripts"))


def check():
    try:
        import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine
    except Exception as exc:
        return {"status": "error", "detail": f"engine import failed: {type(exc).__name__}: {str(exc)[:160]}"}

    try:
        api_key, access_token = engine.resolve_zerodha_credentials()
    except Exception as exc:
        return {"status": "error", "detail": f"credential lookup failed: {type(exc).__name__}"}

    if not api_key:
        return {"status": "no_api_key", "detail": "no Kite API key in KITE_API_KEY, .kite_api_key or .credentials.json"}
    if not access_token:
        return {"status": "no_token", "detail": "no .kite_access_token file found"}

    try:
        from kiteconnect import KiteConnect
        from kiteconnect import exceptions as kite_exc
    except Exception as exc:
        return {"status": "error", "detail": f"kiteconnect import failed: {type(exc).__name__}"}

    try:
        kite = KiteConnect(api_key=api_key, timeout=10)
        kite.set_access_token(access_token)
        kite.ltp(["NSE:NIFTY 50"])
        return {"status": "ok", "detail": ""}
    except kite_exc.TokenException:
        return {"status": "token_invalid", "detail": "Kite rejected the access token (expired or replaced by another login)"}
    except kite_exc.PermissionException:
        return {"status": "token_invalid", "detail": "Kite refused market-data access for this API key"}
    except kite_exc.NetworkException as exc:
        return {"status": "network", "detail": f"Kite network error: {type(exc).__name__}"}
    except Exception as exc:
        name = type(exc).__name__
        if any(word in name for word in ("Connection", "Timeout", "SSL", "Network")):
            return {"status": "network", "detail": f"cannot reach Kite: {name}"}
        return {"status": "error", "detail": f"Kite check failed: {name}"}


if __name__ == "__main__":
    print(json.dumps(check()))

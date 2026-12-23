"""Scan-wide swing limits (23-Dec-2026): a stricter score on weak NIFTY days, and a limit on total money in open trades."""
from dataclasses import replace

BEARISH_MINIMUM_SCORE = 88


def tighten_for_bearish_market(settings):
    """Settings is frozen, so a changed copy is returned (assigning to it used to fail and left the score at 80)."""
    return replace(settings, minimum_candidate_score=max(settings.minimum_candidate_score, BEARISH_MINIMUM_SCORE))


def fit_to_capital(ranked: list[dict], open_trades: list[dict], limit: float) -> tuple[list[dict], list[dict]]:
    """Take picks in rank order while open trades + new picks stay within `limit` rupees.
    Returns (picks that fit, picks left out). A stock already held costs nothing: the registry never adds it twice."""
    held = {str(t.get("symbol", "")).strip().upper() for t in open_trades}
    used = sum(float(t["entry_price"]) * int(t["quantity"]) for t in open_trades)
    fits, left_out = [], []
    for cand in ranked:
        cost = 0.0 if str(cand["symbol"]).strip().upper() in held else float(cand["capital_required"])
        if cost and used + cost > limit:
            left_out.append(cand)
            continue
        used += cost
        fits.append(cand)
    return fits, left_out

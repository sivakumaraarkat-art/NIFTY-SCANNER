"""Offline filter study: recorded-trade audit plus standardized snapshot simulation.

No broker imports, credentials, network calls, or production configuration changes.
Snapshot simulation is deliberately not presented as a production-engine replay.
"""
import argparse
import csv
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from audit_morning_gates import load_gate_functions

ROOT = Path(__file__).resolve().parent.parent
GATES = load_gate_functions(ROOT / 'scripts/NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py')
POLICIES = ('base', 'strict', 'volume_1', 'consistent_volume_1', 'selective_continuation')
STAMP = r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}'


def number(block, label):
    match = re.search(r'^' + re.escape(label) + r'\s*:\s*([\d.]+)', block, re.M)
    return float(match[1]) if match else None


def parse_log(path):
    text = path.read_text(encoding='utf-8-sig', errors='replace')
    snapshots, trades, seen = [], [], set()
    for block in text.split('NIFTY STAGE 8 OI + TECHNICAL + MARKET BIAS SCANNER')[1:]:
        stamp = re.search(r'STAGE 9 - MARKET INFORMATION REPORT\s+(' + STAMP + ')', block)
        expiry = re.search(r'^EXPIRY\s*:\s*(\d{4}-\d{2}-\d{2})', block, re.M)
        spot = number(block, 'INDEX')
        if not stamp or not expiry or spot is None or 'CURRENT STAGE 9' not in block:
            continue
        when = datetime.fromisoformat(stamp[1])
        if when in seen:
            continue
        seen.add(when)
        report_text = block.split('STAGE 9 - MARKET INFORMATION REPORT', 1)[1]
        report_text = report_text.split('CURRENT STAGE 9', 1)[0]
        report = GATES['parse_stage9_block'](report_text.splitlines())
        # Older logs printed the unit suffix (e.g. 1.41x); retain the value,
        # without inventing a missing ratio or changing production parsing.
        ratio_text = str(report.get('volume_ratio') or '').strip()
        if re.fullmatch(r'\d+(?:\.\d+)?x', ratio_text):
            report['volume_ratio'] = float(ratio_text[:-1])
        chain = {}
        for row in re.finditer(r'^\s*(CE|PE)\s+(\d+)\s+([\d.]+)\s+([+-]?[\d.]+)\s+([\d,]+)\s+([+-]?[\d,]+)\s+([\d,]+)', block, re.M):
            kind, strike, price, delta, oi, doi, volume = row.groups()
            chain[(expiry[1], int(strike), kind)] = {
                'price': float(price), 'delta': float(delta),
                'oi': int(oi.replace(',', '')), 'doi': int(doi.replace(',', ''))}
        snapshot = dict(time=when, report=report, spot=spot, expiry=expiry[1],
                        ema9=number(block, 'EMA 9'), ema20=number(block, 'EMA 20'),
                        chain=chain,
                        stage8_lines=block.split('STAGE 9 - MARKET INFORMATION REPORT', 1)[0].splitlines())
        snapshots.append(snapshot)
        for opened in re.finditer(r'\[(' + STAMP + r')\] PAPER TRADE OPENED[^\n]+', block):
            line = opened[0]
            fields = dict(re.findall(r'(\w+)=([^|\n]+)', line))
            if not all(k in fields for k in ('ID', 'STRIKE', 'TYPE')):
                continue
            key = (expiry[1], int(fields['STRIKE'].strip()), fields['TYPE'].strip())
            age = (datetime.fromisoformat(opened[1]) - when).total_seconds()
            if not 0 <= age <= 60:
                continue
            trades.append(dict(id=fields['ID'].strip(), entry_time=opened[1],
                               snapshot=snapshot, key=key))
    closes = {}
    for closed in re.finditer(r'PAPER TRADE CLOSED[^\n]+', text):
        fields = {k: v.strip() for k, v in re.findall(r'([\w&]+)=([^|\n]+)', closed[0])}
        if all(k in fields for k in ('ID', 'ENTRY', 'EXIT', 'REASON')):
            closes[fields['ID']] = dict(pnl=round(float(fields['EXIT'])-float(fields['ENTRY']), 4),
                                       reason=fields['REASON'], exit_time=fields.get('EXIT_TIME'))
    completed = []
    for trade in trades:
        if trade['id'] in closes:
            trade.update(closes[trade['id']])
            completed.append(trade)
    snapshots.sort(key=lambda s: s['time'])
    return snapshots, completed, len(closes)


def accepts(policy, snapshot, key):
    report = snapshot['report']
    if not GATES['evaluate_entry_gate'](report)[0]:
        return False
    ratio = GATES['parse_float'](report.get('volume_ratio'))
    strict = (report.get('confidence') in ('HIGH', 'STRONG')
              and report.get('signal_quality') in ('HIGH', 'STRONG')
              and report.get('volume_status') in ('HIGH', 'STRONG')
              and ratio is not None and 1.25 <= ratio <= 4.5)
    if policy == 'base':
        return True
    if policy == 'strict':
        return strict
    if policy == 'volume_1':
        return ratio is not None and ratio >= 1.0
    consistent = report.get('bias_consistency') == 'STRONG' and ratio is not None and ratio >= 1.0
    if policy == 'consistent_volume_1':
        return consistent
    if policy != 'selective_continuation':
        raise ValueError(policy)
    # Pre-specified natural thresholds: at least average volume, 3/3 bias,
    # EMA trend aligned, and the selected option rising in the current snapshot.
    row = snapshot['chain'].get(key)
    e9, e20 = snapshot['ema9'], snapshot['ema20']
    bearish = report.get('aggregated_bias') == 'BEARISH'
    aligned = e9 is not None and e20 is not None and (e9 < e20 if bearish else e9 > e20)
    return strict or (consistent and aligned and row is not None and row['delta'] > 0)


def metrics(trades, cost=0):
    pnl = [t['pnl'] - cost for t in trades]
    equity = peak = drawdown = 0.0
    for value in pnl:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak-equity)
    return dict(trades=len(pnl), wins=sum(x > 0 for x in pnl),
                points=round(sum(pnl), 2), max_drawdown=round(drawdown, 2))


def simulate(snapshots, policy, cost=0):
    """One position; common 12pt stop/21.6pt target, tier locks, 20min timeout.

    Uses observed future quotes of the exact expiry/strike/type, never interpolates.
    Missing quotes >90sec censor the position and halt new entries for that day.
    Costs are round-trip premium points, also applied to risk locks and cooldowns.
    """
    results, unresolved = [], []
    active = None
    cooldown = datetime.min
    losses = 0
    daily = 0.0
    halted = False
    for s in snapshots:
        now = s['time']
        if active:
            row = s['chain'].get(active['key'])
            if (now-active['last_quote']).total_seconds() > 90:
                unresolved.append(dict(entry_time=str(active['start']), reason='QUOTE_GAP_OVER_90S'))
                active = None
                halted = True
            elif row:
                price = row['price']
                active['last_quote'] = now
                gain = price-active['price']
                active['peak'] = max(active['peak'], gain)
                peak = active['peak']
                stop = -12.0
                if peak >= 10:
                    stop = max(stop, 4.0)
                if peak >= 18:
                    stop = max(stop, 10.0)
                if peak >= 28:
                    stop = max(stop, peak-10)
                reason = ('STOP_OR_LOCK' if gain <= stop else 'TARGET' if gain >= 21.6
                          else 'TIMEOUT' if now-active['start'] >= timedelta(minutes=20)
                          else 'CUTOFF' if now.strftime('%H:%M') >= '15:25' else None)
                if reason:
                    results.append(dict(entry_time=str(active['start']), exit_time=str(now),
                                        key=str(active['key']), pnl=round(gain, 4), reason=reason))
                    net = gain-cost
                    daily += net
                    losses = losses+1 if net < 0 else 0
                    cooldown = now+timedelta(seconds=900 if net < 0 else 0)
                    active = None
                    continue  # Do not re-enter on the exit snapshot.
        if active or halted or now < cooldown or losses >= 2 or daily <= -24:
            continue
        if not '09:15' <= now.strftime('%H:%M') < '15:20':
            continue
        kind = 'PE' if s['report'].get('aggregated_bias') == 'BEARISH' else 'CE'
        candidates = [(k, r) for k, r in s['chain'].items()
                      if k[2] == kind and 100 <= r['price'] <= 150 and abs(k[1]-s['spot']) <= 200]
        # Same deterministic proxy contract selector for all policies.
        candidates.sort(key=lambda kr: (-kr[1]['oi'], abs(kr[0][1]-s['spot']), kr[0]))
        if not candidates:
            continue
        key, row = candidates[0]
        if accepts(policy, s, key):
            active = dict(key=key, price=row['price'], peak=0.0, start=now, last_quote=now)
    if active:
        unresolved.append(dict(entry_time=str(active['start']), reason='NO_OBSERVED_EXIT_BEFORE_LOG_END'))
    return results, unresolved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--logs', nargs='+', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    summary, actual_rows, simulated_rows = [], [], []
    inventory = []
    for path in args.logs:
        snapshots, actual, close_count = parse_log(path)
        days = sorted({s['time'].date() for s in snapshots})
        inventory.append(dict(path=str(path), snapshots=len(snapshots), parsed_trades=len(actual),
                              close_events=close_count, days=[str(d) for d in days]))
        for t in actual:
            s, key = t['snapshot'], t['key']
            row = dict(id=t['id'], entry_time=t['entry_time'], pnl=t['pnl'], reason=t['reason'],
                       **{k:s['report'].get(k) for k in ('confidence','signal_quality','volume_status','volume_ratio','bias_consistency')},
                       ema9=s['ema9'], ema20=s['ema20'], option_delta=s['chain'].get(key,{}).get('delta'))
            row.update({p:accepts(p,s,key) for p in POLICIES})
            actual_rows.append(row)
        for day in days:
            day_snapshots = [s for s in snapshots if s['time'].date() == day]
            day_actual = [t for t in actual if t['snapshot']['time'].date() == day]
            for policy in POLICIES:
                kept = [t for t in day_actual if accepts(policy,t['snapshot'],t['key'])]
                for cost in (0, 1, 2):
                    summary.append(dict(day=str(day), kind='recorded_filter_only', policy=policy,
                                        cost=cost, unresolved=0, **metrics(kept,cost)))
                    simulated, unresolved = simulate(day_snapshots, policy, cost)
                    summary.append(dict(day=str(day), kind='snapshot_simulation', policy=policy,
                                        cost=cost, unresolved=len(unresolved), **metrics(simulated,cost)))
                    for trade in simulated:
                        simulated_rows.append(dict(day=str(day),policy=policy,cost=cost,**trade))
    for name, rows in (('summary',summary),('recorded_trades',actual_rows),('simulated_trades',simulated_rows)):
        with (args.output/f'{name}.csv').open('w',newline='',encoding='utf-8') as handle:
            if rows:
                writer=csv.DictWriter(handle,fieldnames=list(rows[0]))
                writer.writeheader();writer.writerows(rows)
    (args.output/'inventory.json').write_text(json.dumps(inventory,indent=2),encoding='utf-8')
    print(json.dumps(inventory,indent=2))
    for row in summary:
        if row['cost'] == 0:
            print(row)


if __name__ == '__main__':
    main()

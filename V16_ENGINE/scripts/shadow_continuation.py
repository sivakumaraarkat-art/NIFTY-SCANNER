"""Offline, isolated strict/continuation shadow evaluation of a completed journal.

Never connects to the broker or Telegram. The journal's callback receipt order is
replayed; reported results are shadow estimates, not fills or execution guarantees.
"""
import argparse
import copy
import hashlib
import io
import json
import socket
from collections import Counter
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests
import backtest_production_replay as replay
from backtest_entry_filters import number, metrics

engine, selector = replay.engine, replay.selector
POLICIES = ('strict', 'continuation', 'continuation_ema9_5')


def shadow_gate(policy, paper, broker, strict_gate, report, mode):
    strict = strict_gate(report, mode)
    if policy == 'strict' or strict[0] or mode != 'NORMAL':
        return strict
    if broker.snapshot.get('spot') is None:
        return False, 'SHADOW_STALE_SPOT'
    decision = replay.continuation_gate(paper, broker, strict_gate, report, mode)
    if policy != 'continuation_ema9_5' or not decision[0]:
        return decision
    ema9 = broker.snapshot.get('ema9')
    if ema9 is None:
        return False, 'SHADOW_EMA9_MISSING'
    direction = 1 if engine.normalize_bias(report.get('aggregated_bias')) == 'BULLISH' else -1
    clearance = direction * (broker.snapshot['spot'] - ema9)
    if clearance < 5.0:
        return False, 'CONTINUATION_EMA9_DISTANCE_BELOW_5'
    return True, 'CONTINUATION_EMA9_5_CONFIRMED'


def read_journal(path):
    events=[]
    previous=0
    for line in path.read_text(encoding='utf-8').splitlines():
        event=json.loads(line)
        if event.get('schema') != 1 or event['seq'] != previous+1:
            raise ValueError('Unsupported schema or dropped/out-of-order journal events')
        if event.get('dropped') or event.get('writer_errors'):
            raise ValueError('Capture reported lost events or disk errors')
        if events and event['monotonic_ns'] < events[-1]['monotonic_ns']:
            raise ValueError('Journal monotonic clock moved backwards')
        datetime.fromisoformat(event['received_at'])
        if events and datetime.fromisoformat(event['received_at']) < datetime.fromisoformat(events[-1]['received_at']):
            raise ValueError('Receipt clock moved backwards; session requires timestamp repair')
        events.append(event);previous=event['seq']
    if not events or events[0]['kind']!='session_start' or events[-1]['kind']!='session_end':
        raise ValueError('Requires a completed session_start/session_end journal')
    if events[0].get('initial_position'):
        raise ValueError('Session began with a recovered position; flat shadow initialization is invalid')
    return events


class JournalBroker:
    def __init__(self):
        self.cache={}
        self.quotes={}
        self.snapshot={}
        self.now=None
        self.missing=Counter()

    def ltp(self,symbols):
        if isinstance(symbols,str):symbols=[symbols]
        response={}
        for symbol in symbols:
            quote=self.quotes.get(symbol)
            if quote and 0 <= (self.now-quote[1]).total_seconds() <= 5:
                response[symbol]={'last_price':quote[0]}
            else:
                self.missing[symbol]+=1
        return response

    def consume(self,event):
        self.now=datetime.fromisoformat(event['received_at'])
        if event['kind']=='instrument_cache':
            self.cache.update({(c['expiry'],int(c['strike']),c['kind']):c['symbol']
                               for c in event['contracts']})
        elif event['kind']=='quotes':
            for symbol in event.get('requested',[]):
                self.quotes.pop(symbol,None)
            for symbol,row in event['quotes'].items():
                price=engine.parse_float(row.get('last_price'))
                if price is not None and price>0:self.quotes[symbol]=(price,self.now)
        elif event['kind']=='quote_error':
            for symbol in event.get('requested',[]):self.quotes.pop(symbol,None)


def snapshot_for_report(event,broker):
    lines=event['stage8_lines']; text='\n'.join(lines)
    expiry=next((line.partition(':')[2].strip() for line in lines
                 if line.strip().startswith('EXPIRY') and ':' in line),None)
    chain={}
    for line in lines:
        parts=line.split()
        if len(parts)>=7 and parts[0] in ('CE','PE'):
            try:
                strike=int(parts[1]);delta=float(parts[3])
                for key in broker.cache:
                    if key[0]==expiry and key[1:]==(strike,parts[0]):chain[key]={'delta':delta}
            except ValueError:pass
    spot=broker.ltp(['NSE:NIFTY 50']).get('NSE:NIFTY 50',{}).get('last_price')
    return dict(spot=spot,stage8_lines=lines,ema9=number(text,'EMA 9'),
                ema20=number(text,'EMA 20'),chain=chain)


def run_shadow(events,policy,output,observer=None):
    if policy not in POLICIES:
        raise ValueError(f'Unknown shadow policy: {policy}')
    output.mkdir(parents=True,exist_ok=False)
    broker=JournalBroker();broker.now=datetime.fromisoformat(events[0]['received_at'])
    replay.ReplayClock.value=broker.now
    strict_gate=engine.evaluate_mode_entry_gate
    closes=[];entries=[];issues=Counter();buffer=io.StringIO()
    last_spot=last_options=None
    with ExitStack() as stack,redirect_stdout(buffer):
        for target,name,value in (
            (engine,'datetime',replay.ReplayClock),(selector,'datetime',replay.ReplayClock),
            (engine,'NFO_INSTRUMENT_CACHE',broker.cache),(engine,'NFO_CACHE_LOADED',True),
            (engine,'create_kite_client',replay.forbid_network),(engine,'load_credentials',replay.forbid_network),
            (engine,'get_telegram_gui',replay.forbid_network),
            (socket.socket,'connect',replay.forbid_network),
            (requests.sessions.Session,'request',replay.forbid_network),
            (engine,'time',SimpleNamespace(sleep=lambda _:None))):
            stack.enter_context(patch.object(target,name,value))
        args=SimpleNamespace(**events[0]['args'])
        paper=replay.production_factory(args,output/'paper_events.csv',replay.RecordingTelegram())
        def gate(report,mode='NORMAL'):
            return shadow_gate(policy,paper,broker,strict_gate,report,mode)
        stack.enter_context(patch.object(engine,'evaluate_mode_entry_gate',gate))
        original_open=paper.open_position
        def opened(*a,**kw):
            was_open = bool(paper.position)
            result=original_open(*a,**kw)
            if paper.position and not was_open:
                entries.append(dict(time=paper.entry_time,mode=paper.entry_mode,
                                    id=paper.current_trade_id,kind=paper.option_type,strike=paper.option_strike,
                                    structure_available=paper.v14_support is not None and paper.v14_resistance is not None))
                if observer:
                    observer(dict(event='entry',policy=policy,**entries[-1],
                                  entry=paper.entry_price,stop=paper.stop_loss,target=paper.target,
                                  expiry=str(paper.option_expiry_date),symbol=paper.option_symbol,
                                  observed_at=broker.now.isoformat(),
                                  capture_issues=dict(issues),
                                  missing_quote_reads=sum(broker.missing.values())))
            return result
        stack.enter_context(patch.object(paper,'open_position',opened))
        original_close=paper.close_active_position
        def closed(price,reason,report=None):
            row=dict(entry_time=paper.entry_time,exit_time=paper._now(),
                     id=paper.current_trade_id,pnl=paper._trade_pnl_points(paper.position,price),reason=reason,
                     strike=paper.option_strike,kind=paper.option_type,
                     entry=paper.entry_price,exit=price)
            result=original_close(price,reason,report)
            if result is not None:
                closes.append(row)
                if observer:
                    observer(dict(event='exit',policy=policy,**row,observed_at=broker.now.isoformat(),
                                  capture_issues=dict(issues)))
            return result
        stack.enter_context(patch.object(paper,'close_active_position',closed))
        for event in events:
            broker.consume(event)
            replay.ReplayClock.value=broker.now
            kind=event['kind'];now=broker.now.astimezone(engine.IST)
            if kind in ('capture_gap','quote_error'):issues[kind]+=1
            if kind=='spot_sample':
                if last_spot and (broker.now-last_spot).total_seconds()>3:issues['spot_gap_over_3s']+=1
                last_spot=broker.now
                price=engine.parse_float(event['price'])
                if price is None:issues['missing_spot']+=1;continue
                sample_time=datetime.fromisoformat(event.get('sampled_at',event['received_at'])).astimezone(engine.IST)
                if engine.is_spike_monitoring_allowed(sample_time):
                    paper._v11_update_nifty_structure(price,sample_time)
                    paper._v14_publish_structure_update(price)
                    paper.sample_spike_fast(price,sample_time,broker,paper.last_report_snapshot)
            elif kind=='option_sample':
                if last_options and (broker.now-last_options).total_seconds()>6:issues['option_gap_over_6s']+=1
                last_options=broker.now
                if paper.position and 'NFO:'+paper.option_symbol not in event['requested']:
                    continue
                if engine.is_force_exit_time_reached(now):
                    paper.market_close_position(broker,reason='MARKET_CUTOFF')
                elif engine.is_market_hours():
                    paper.monitor_open_position_fast(broker,now)
            elif kind=='stage9_complete':
                broker.snapshot=snapshot_for_report(event,broker)
                if broker.snapshot['spot'] is None:
                    issues['report_without_fresh_spot']+=1;continue
                paper.handle_report(copy.deepcopy(event['report']),broker,event['stage8_lines'])
        summary=dict(policy=policy,**metrics(closes),unresolved=paper.position is not None,
                     minimum_ema9_distance=5.0 if policy=='continuation_ema9_5' else None,
                     entries_without_structure=sum(not r['structure_available'] for r in entries),
                     capture_issues=dict(issues),missing_or_stale_quote_reads=sum(broker.missing.values()),
                     status='SHADOW_ONLY_REVIEW_COVERAGE_BEFORE_INTERPRETING')
    (output/'runtime.log').write_text(buffer.getvalue(),encoding='utf-8')
    if any(marker in buffer.getvalue() for marker in ('Fast monitor error:', 'S/R UPDATE WARNING', 'Traceback')):
        raise RuntimeError(f'Shadow runtime error; inspect {output}/runtime.log')
    replay.write_csv(output/'trades.csv',closes);replay.write_csv(output/'entries.csv',entries)
    (output/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--journal',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    events=read_journal(args.journal)
    for path in (Path(engine.__file__),Path(selector.__file__),replay.ROOT/'production_config.json',
                 replay.ROOT/'market_holidays.json',Path(__file__),
                 replay.ROOT/'scripts/replay_capture.py',Path(replay.__file__)):
        if events[0]['hashes'].get(path.name)!=hashlib.sha256(path.read_bytes()).hexdigest():
            parser.error(f'Capture/source mismatch: {path.name}; use the captured source/configuration')
    args.output.mkdir(parents=True,exist_ok=False)
    results=[run_shadow(events,policy,args.output/policy) for policy in POLICIES]
    (args.output/'comparison.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
    print(json.dumps(results,indent=2))


if __name__=='__main__':main()

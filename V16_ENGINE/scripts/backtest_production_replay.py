"""Observed-snapshot replay through production PaperTradeManager methods.

Only clock, broker transport, notification transport, output paths and the
experimental NORMAL confirmation gate are replaced. No production file edits.
"""
import argparse
import ast
import copy
import csv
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
import NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT as engine
import nifty_contract_selector as selector
from backtest_entry_filters import parse_log, metrics

ROOT = Path(__file__).resolve().parent.parent


class ReplayClock(datetime):
    value = None

    @classmethod
    def now(cls, tz=None):
        if cls.value is None:
            raise RuntimeError('Replay clock was not initialized')
        value = cls.fromisoformat(cls.value.isoformat())
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)


class NoNetworkError(BaseException):
    """Fail outside production's broad Exception handlers."""


def forbid_network(*args, **kwargs):
    raise NoNetworkError('Network/credential access is forbidden in replay')


class RecordingTelegram:
    def __init__(self):
        self.events = []

    def __getattr__(self, name):
        def capture(*args, **kwargs):
            self.events.append((name, copy.deepcopy(args), copy.deepcopy(kwargs)))
            return True
        return capture


class SnapshotBroker:
    """Opaque replay symbols preserve identity, never pretend to be real NFO symbols."""
    def __init__(self):
        self.snapshot = None
        self.cache = {}
        self.calls = Counter()

    def advance(self, snapshot):
        self.snapshot = snapshot
        # Add only contracts already observed. Never read future chain membership.
        for expiry, strike, kind in snapshot['chain']:
            self.cache[(expiry, strike, kind)] = f'REPLAY_{expiry}_{strike}_{kind}'

    def ltp(self, symbols):
        self.calls['ltp'] += 1
        if isinstance(symbols, str):
            symbols = [symbols]
        response = {}
        current = self.snapshot or {}
        quotes = {f'NFO:{self.cache[key]}': row['price']
                  for key, row in current.get('chain', {}).items()}
        for symbol in symbols:
            if symbol in ('NSE:NIFTY 50', 'NSE:NIFTY') and current.get('spot') is not None:
                response[symbol] = {'last_price': current['spot']}
            elif symbol in quotes:
                response[symbol] = {'last_price': quotes[symbol]}
        return response


def production_factory(args, csv_path, telegram):
    """Execute the exact constructor/configuration segment of run_stage10.

    Avoid running its process lock, archiving, subprocesses, credentials, or threads.
    AST selection fails closed if the production setup boundaries change.
    """
    tree = ast.parse(Path(engine.__file__).read_text(encoding='utf-8-sig'))
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'run_stage10')
    def assigns(node, name):
        return isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)
    start = next(i for i,n in enumerate(run.body) if assigns(n, 'paper'))
    end = next(i for i,n in enumerate(run.body) if i > start and assigns(n, 'kite_client'))
    setup = ast.Module(body=run.body[start:end], type_ignores=[])
    local = dict(args=args, csv_path=csv_path, telegram_gui=telegram,
                 postgres_db=None, session_id='OFFLINE_REPLAY')
    exec(compile(setup, str(engine.__file__), 'exec'), engine.__dict__, local)
    return local['paper']


def continuation_gate(paper, broker, strict_gate, report, mode):
    allowed, reason = strict_gate(report, mode)
    if allowed or mode != 'NORMAL':
        return allowed, reason
    if not engine.evaluate_entry_gate(report)[0]:
        return False, reason
    snapshot = broker.snapshot
    ratio = engine.parse_float(report.get('volume_ratio'))
    e9, e20 = snapshot['ema9'], snapshot['ema20']
    bias = engine.normalize_bias(report.get('aggregated_bias'))
    aligned = e9 is not None and e20 is not None and (e9 < e20 if bias == 'BEARISH' else e9 > e20)
    if not (report.get('bias_consistency') == 'STRONG' and ratio is not None and ratio >= 1 and aligned):
        return False, 'CONTINUATION_CONTEXT_REJECTED'
    # Preview the real contract selector with the same inputs as handle_report.
    kind, _, _ = paper._select_best_option_type(report, bias)
    contract = engine.select_contract(
        engine.NFO_INSTRUMENT_CACHE, nifty_ltp=snapshot['spot'], option_type=kind,
        stage8_metrics=engine.extract_option_metrics_from_stage8_output(snapshot['stage8_lines'],kind),
        min_premium=paper.normal_min_premium, max_premium=paper.normal_max_premium,
        search_points=min(paper.normal_search_points,paper.normal_max_strike_distance_points),
        require_premium=True)
    if not contract:
        return False, 'CONTINUATION_NO_CONTRACT'
    key=(contract['expiry_date'].isoformat(),contract['strike'],kind)
    row=snapshot['chain'].get(key)
    if not row or row['delta'] <= 0:
        return False, 'CONTINUATION_OPTION_NOT_RISING'
    return True, 'CONTINUATION_CONFIRMED'


def write_csv(path, rows):
    if rows:
        with path.open('w',newline='',encoding='utf-8') as handle:
            writer=csv.DictWriter(handle,fieldnames=list(rows[0]))
            writer.writeheader(); writer.writerows(rows)


def replay(snapshots, policy, order, output, rules_version=None, config_path=None):
    if policy not in ('strict','continuation') or order not in ('monitor_first','report_first'):
        raise ValueError('Unknown replay policy/order')
    if not snapshots or len({s['time'].date() for s in snapshots}) != 1:
        raise ValueError('Replay requires exactly one nonempty session')
    if any(a['time'] >= b['time'] for a,b in zip(snapshots,snapshots[1:])):
        raise ValueError('Snapshots must have unique increasing timestamps')
    output.mkdir(parents=True,exist_ok=False)
    ReplayClock.value=snapshots[0]['time'].replace(tzinfo=engine.IST)
    broker=SnapshotBroker()
    telegram=RecordingTelegram()
    coverage=Counter()
    trace=[]
    trades=[]
    entries=[]
    missing=[]
    buffer=io.StringIO()
    strict_gate=engine.evaluate_mode_entry_gate
    with ExitStack() as stack, redirect_stdout(buffer):
        for target,name,value in (
            (engine,'datetime',ReplayClock),(selector,'datetime',ReplayClock),
            (engine,'NFO_INSTRUMENT_CACHE',broker.cache),(engine,'NFO_CACHE_LOADED',True),
            (engine,'create_kite_client',forbid_network),(engine,'load_credentials',forbid_network),
            (engine,'get_telegram_gui',forbid_network),
            (socket.socket,'connect',forbid_network),
            (requests.sessions.Session,'request',forbid_network),
            (engine,'time',SimpleNamespace(sleep=lambda _:None))):
            stack.enter_context(patch.object(target,name,value))
        args=engine.apply_runtime_config(engine.build_arg_parser().parse_args(
            ['--config-path',str(config_path or ROOT/'production_config.json')]))
        paper=production_factory(args,output/'engine_events.csv',telegram)
        # Optional rule set for the replay ("v14_9" or "v16"); None keeps the engine default.
        if rules_version is not None:
            paper.rules_version=engine.v16_rules.normalize_version(rules_version)
        effective={name:getattr(paper,name) for name in (
            'lot_size','exit_cooldown_seconds','contract_reentry_cooldown_seconds',
            'stagnation_minutes','normal_min_premium','normal_max_premium',
            'normal_search_points','normal_max_strike_distance_points',
            'v14_entry_grace_seconds','v14_trailing_trigger','v14_trailing_distance')}
        # Observers delegate to original methods without changing their results.
        names=('handle_report','monitor_open_position_fast','sample_spike_fast',
               '_v14_spike_entry_gate','_v14_evaluate_price_momentum_and_structure_gates',
               '_v148_select_entry_mode','_v149_entry_allowed','_v14_should_exit',
               '_v14_initial_risk','_v14_update_trailing','market_close_position')
        for name in names:
            original=getattr(paper,name)
            def observed(*a,_name=name,_original=original,**kw):
                coverage[_name]+=1
                return _original(*a,**kw)
            stack.enter_context(patch.object(paper,name,observed))
        for name in ('evaluate_near_strike_support','select_contract','validate_weekly_nifty_expiry_for_trade'):
            original=getattr(engine,name)
            def observed_global(*a,_name=name,_original=original,**kw):
                coverage[_name]+=1
                return _original(*a,**kw)
            stack.enter_context(patch.object(engine,name,observed_global))
        last_decision={}
        def gate(report,mode='NORMAL'):
            coverage['evaluate_mode_entry_gate']+=1
            result=(strict_gate(report,mode) if policy=='strict' else
                    continuation_gate(paper,broker,strict_gate,report,mode))
            last_decision.update(mode=mode,gate=result[1])
            return result
        stack.enter_context(patch.object(engine,'evaluate_mode_entry_gate',gate))
        original_close=paper.close_active_position
        original_open=paper.open_position
        def open_position(*a,**kw):
            result=original_open(*a,**kw)
            if paper.position:
                entries.append(dict(id=paper.current_trade_id,time=paper.entry_time,
                                    mode=paper.entry_mode,gate=last_decision.get('gate',''),
                                    support=paper.v14_support,resistance=paper.v14_resistance,
                                    structure_available=paper.v14_support is not None and paper.v14_resistance is not None))
            return result
        stack.enter_context(patch.object(paper,'open_position',open_position))
        def close(price,reason,report=None):
            record=dict(id=paper.current_trade_id,entry_time=paper.entry_time,
                        exit_time=paper._now(),mode=paper.entry_mode,
                        strike=paper.option_strike,kind=paper.option_type,
                        expiry=str(paper.option_expiry_date),entry=paper.entry_price,
                        exit=price,pnl=round(paper._trade_pnl_points(paper.position,price),6),reason=reason)
            result=original_close(price,reason,report)
            if result is not None:
                trades.append(record)
            return result
        stack.enter_context(patch.object(paper,'close_active_position',close))
        for snapshot in snapshots:
            ReplayClock.value=snapshot['time'].replace(tzinfo=engine.IST)
            now=ReplayClock.now(engine.IST)
            broker.advance(snapshot)
            last_decision.clear()
            before=len(trades)
            if trace and paper.position:
                previous=datetime.fromisoformat(trace[-1]['time'])
                if (now-previous).total_seconds()>90:
                    missing.append(dict(time=str(now),id=paper.current_trade_id,reason='OBSERVATION_GAP_OVER_90S'))
                    break
            # Every read below sees this observed snapshot; no stale quote carry-forward.
            if paper.position:
                key=(str(paper.option_expiry_date),paper.option_strike,paper.option_type)
                if key not in snapshot['chain']:
                    missing.append(dict(time=str(now),id=paper.current_trade_id,reason='ACTIVE_CONTRACT_QUOTE_MISSING'))
                    break  # Censor and stop instead of producing an unobserved exit.
            if engine.is_force_exit_time_reached(now):
                paper.market_close_position(broker,reason='MARKET_CUTOFF')
                break
            def monitor():
                if engine.is_market_hours():
                    paper.monitor_open_position_fast(broker,now)
                    if engine.is_spike_monitoring_allowed(now):
                        paper._v11_update_nifty_structure(snapshot['spot'],now)
                        paper._v14_publish_structure_update(snapshot['spot'])
                        paper.sample_spike_fast(snapshot['spot'],now,broker,paper.last_report_snapshot)
            def report():
                paper.handle_report(copy.deepcopy(snapshot['report']),broker,snapshot['stage8_lines'])
            if order=='monitor_first':
                monitor();report()
            else:
                report();monitor()
            trace.append(dict(time=str(now),position=paper.position,trade_id=paper.current_trade_id,
                              mode=last_decision.get('mode',''),gate=last_decision.get('gate',''),
                              closes=len(trades)-before,locked=paper.v149_trading_locked,
                              lock_reason=paper.v149_lock_reason,
                              support=paper.v14_support,resistance=paper.v14_resistance))
        unresolved=None
        if paper.position:
            unresolved=dict(id=paper.current_trade_id,entry_time=paper.entry_time,
                            reason=missing[-1]['reason'] if missing else 'NO_OBSERVED_EXIT_BEFORE_LOG_END')
        summary=dict(day=str(snapshots[0]['time'].date()),policy=policy,order=order,
                     rules_version=paper.rules_version,
                     **metrics(trades),after_cost_1=metrics(trades,1)['points'],
                     after_cost_2=metrics(trades,2)['points'],unresolved=unresolved,
                     processed=len(trace),snapshots=len(snapshots),coverage=dict(coverage),
                     effective=effective,broker_calls=dict(broker.calls),
                     entries_without_structure=sum(not e['structure_available'] for e in entries),
                     validation_status='DIAGNOSTIC_ONLY_SPARSE_INPUTS',
                     max_snapshot_gap_seconds=max(((b['time']-a['time']).total_seconds()
                         for a,b in zip(snapshots,snapshots[1:])),default=0))
    logs=buffer.getvalue()
    (output/'runtime.log').write_text(logs,encoding='utf-8')
    if any(marker in logs for marker in ('Fast monitor error:','S/R UPDATE WARNING','Traceback')):
        raise RuntimeError(f'Production replay emitted a runtime error: {output}')
    write_csv(output/'trades.csv',trades)
    write_csv(output/'entries.csv',entries)
    write_csv(output/'trace.csv',trace)
    (output/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--logs',nargs='+',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    summaries=[]
    inputs={}
    for path in args.logs:
        snapshots,_,_=parse_log(path)
        inputs[str(path)]=hashlib.sha256(path.read_bytes()).hexdigest()
        for day in sorted({s['time'].date() for s in snapshots}):
            session=[s for s in snapshots if s['time'].date()==day]
            for policy in ('strict','continuation'):
                for order in ('monitor_first','report_first'):
                    summary=replay(session,policy,order,args.output/f'{day}_{policy}_{order}')
                    summaries.append(summary)
                    print({k:v for k,v in summary.items() if k not in ('coverage','effective','broker_calls')})
    for path in (Path(engine.__file__),Path(selector.__file__),ROOT/'production_config.json',
                 ROOT/'market_holidays.json',ROOT/'scripts/backtest_entry_filters.py',
                 ROOT/'scripts/audit_morning_gates.py',Path(__file__)):
        inputs[str(path)]=hashlib.sha256(path.read_bytes()).hexdigest()
    (args.output/'manifest.json').write_text(json.dumps(inputs,indent=2),encoding='utf-8')
    (args.output/'summary.json').write_text(json.dumps(summaries,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()

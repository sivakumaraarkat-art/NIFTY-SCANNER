"""Best-effort market journal. Never makes orders or changes strategy state."""
import atexit
import hashlib
import json
import queue
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


class Journal:
    def __init__(self, directory, capacity=8192):
        self.path = Path(directory) / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
                                       + '_' + uuid.uuid4().hex[:12] + '.jsonl')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open('x', encoding='utf-8', buffering=1)
        self.queue = queue.Queue(maxsize=capacity)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.sequence = self.dropped = self.errors = 0
        self.closed = False
        self.worker = threading.Thread(target=self._write, name='replay-journal', daemon=True)
        self.worker.start()

    def emit(self, kind, **payload):
        try:
            with self.lock:
                if self.closed:
                    return False
                self.sequence += 1
                event = dict(schema=1, seq=self.sequence, received_at=utc_now(),
                             monotonic_ns=time.monotonic_ns(), kind=kind,
                             dropped=self.dropped, writer_errors=self.errors, **payload)
                self.queue.put_nowait(event)
            return True
        except Exception:
            self.dropped += 1
            return False

    def _write(self):
        try:
            while not self.stop.is_set() or not self.queue.empty():
                try:
                    event = self.queue.get(timeout=.2)
                except queue.Empty:
                    continue
                try:
                    self.handle.write(json.dumps(event, default=str, allow_nan=False) + '\n')
                except Exception:
                    self.errors += 1
                    if self.errors == 1:
                        print('REPLAY CAPTURE WARNING: writer failed; session is incomplete.')
                finally:
                    self.queue.task_done()
        finally:
            self.handle.close()

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.emit('session_end')
            self.closed = True
        self.stop.set()
        self.worker.join(timeout=5)


class CapturedBroker:
    """Read-only decorator; every underlying response/exception is preserved."""
    def __init__(self, broker, journal):
        self.broker, self.journal = broker, journal

    def __getattr__(self, name):
        return getattr(self.broker, name)

    def _emit(self,kind,**payload):
        try:
            self.journal.emit(kind,**payload)
        except Exception:
            pass

    def ltp(self, symbols):
        started = utc_now()
        try:
            result = self.broker.ltp(symbols)
        except Exception as exc:
            self._emit('quote_error', started_at=started,
                              source=threading.current_thread().name, error_type=type(exc).__name__,
                              requested=list(symbols) if not isinstance(symbols,str) else [symbols])
            raise
        try:
            quotes = {symbol: {'last_price': row.get('last_price'),
                               'instrument_token': row.get('instrument_token')}
                      for symbol, row in result.items() if isinstance(row, dict)}
            self._emit('quotes', started_at=started,
                              source=threading.current_thread().name,
                              requested=list(symbols) if not isinstance(symbols, str) else [symbols],
                              quotes=quotes)
        except Exception:
            pass
        return result


class Capture:
    def __init__(self, broker, paper, args, engine_file, cache_provider, market_open):
        self.paper, self.cache_provider, self.market_open = paper, cache_provider, market_open
        self.stop = threading.Event()
        self.spot = None
        self.retained = set()
        self.last_cache = None
        root = Path(engine_file).parent.parent
        hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (Path(engine_file),root/'scripts/nifty_contract_selector.py',
                            root/'production_config.json',root/'market_holidays.json',
                            Path(__file__),root/'scripts/shadow_continuation.py',
                            root/'scripts/backtest_production_replay.py') if p.exists()}
        # Arguments contain strategy/runtime parameters, not credential files or API responses.
        parameters = {k:v for k,v in vars(args).items() if isinstance(v,(str,int,float,bool,type(None)))}
        effective = {k:v for k,v in vars(paper).items()
                     if isinstance(v,(int,float,bool,type(None))) or k in ('entry_mode','instrument')}
        self.journal = Journal(root / 'logs' / 'replay')
        self.broker = CapturedBroker(broker, self.journal) if broker is not None else None
        self.journal.emit('session_start', hashes=hashes, args=parameters, effective=effective,
                          initial_position=paper.position, nominal_spot_seconds=2,
                          nominal_option_seconds=4, shadow_policy='continuation_v1',
                          timestamp_semantics='API receipt time; LTP endpoint has no exchange tick timestamp')
        self.worker = threading.Thread(target=self._sample_options, name='replay-options', daemon=True)
        try:
            self.worker.start()
        except Exception:
            self.journal.close()
            raise
        atexit.register(self.close)

    def emit(self, kind, **data):
        try:
            return self.journal.emit(kind, **data)
        except Exception:
            return False

    def spot_sample(self, price, sampled_at):
        self.spot = price
        self.emit('spot_sample', price=price, sampled_at=sampled_at.isoformat())

    def report(self, report, stage8_lines, phase):
        self.emit('stage9_'+phase, report=dict(report), stage8_lines=list(stage8_lines or []))

    def sample_options_once(self):
        cache = dict(self.cache_provider())
        identity = tuple(sorted(cache.items()))
        if identity != self.last_cache:
            self.emit('instrument_cache', contracts=[dict(expiry=k[0],strike=k[1],kind=k[2],symbol=v)
                                                     for k,v in identity])
            self.last_cache = identity
        if self.spot is None or not cache:
            self.emit('capture_gap', reason='SPOT_OR_INSTRUMENT_CACHE_UNAVAILABLE')
            return
        expiry = min(k[0] for k in cache)
        # Retain all previously observed nearby contracts so hypothetical positions
        # remain quoted when the live strategy is flat or the ATM moves away.
        self.retained.update(v for k,v in cache.items()
                             if k[0] == expiry and abs(k[1]-self.spot) <= 250)
        if self.paper.option_symbol:
            self.retained.add(self.paper.option_symbol)
        symbols = sorted('NFO:'+s for s in self.retained)
        started = time.monotonic()
        for offset in range(0,len(symbols),100):
            batch = symbols[offset:offset+100]
            response = self.broker.ltp(batch)
            self.emit('option_sample', requested=batch,
                      quotes={s:response.get(s,{}).get('last_price') for s in batch},
                      duration_seconds=time.monotonic()-started)
        self.emit('capture_health', retained_contracts=len(symbols),
                  duration_seconds=time.monotonic()-started)

    def _sample_options(self):
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                if self.broker is not None and self.market_open():
                    self.sample_options_once()
            except Exception as exc:
                self.emit('capture_gap', reason='OPTION_SAMPLE_ERROR',error_type=type(exc).__name__)
            self.stop.wait(max(.1,4-(time.monotonic()-started)))

    def close(self):
        self.stop.set()
        self.worker.join(timeout=5)
        self.journal.close()


class DisabledCapture:
    def __init__(self, broker):
        self.broker = broker
    def emit(self,*args,**kwargs): return False
    def spot_sample(self,*args,**kwargs): pass
    def report(self,*args,**kwargs): pass
    def close(self): pass


def start_capture(broker, paper, args, engine_file, cache_provider, market_open):
    if getattr(args,'disable_replay_capture',False):
        return DisabledCapture(broker)
    try:
        capture = Capture(broker,paper,args,engine_file,cache_provider,market_open)
        print(f'REPLAY CAPTURE: {capture.journal.path}')
        return capture
    except Exception as exc:
        print(f'REPLAY CAPTURE DISABLED: {type(exc).__name__}')
        return DisabledCapture(broker)

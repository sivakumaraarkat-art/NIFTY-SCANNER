"""Display-only entry checklist. No orders and no changes to strategy gates."""
from datetime import datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')


class EntryConfirmation:
    def __init__(self, lookback=6, tolerance=2.0, max_age_minutes=20):
        self.lookback = lookback
        self.tolerance = tolerance
        self.max_age = timedelta(minutes=max_age_minutes)
        self.reset()

    def reset(self):
        self.setup = None
        self.last_bar = None
        self.context = None
        self.oi_streak = 0
        self.last_poll = None
        self.last_quotes = None

    def update(self, candles, options, spot, expiry, now=None):
        now = now or datetime.now(IST)
        context = (now.date(), str(expiry))
        if context != self.context or (self.last_poll and now - self.last_poll > timedelta(seconds=90)):
            self.reset()
            self.context = context
        self.last_poll = now
        checks = dict(data=False, breakout=False, retest=False, premium=False, oi=False)
        reasons = dict(data='Fresh completed 5-minute candles and option quotes',
                       breakout='5-minute close outside the prior six-candle range',
                       retest='Later candle retests the level and closes away from it',
                       premium='Selected option rises and holds at least 95% of breakout premium',
                       oi='Two consecutive fresh polls with supportive call AND put price/OI changes')

        def result():
            setup = self.setup or {}
            ready = all(checks.values())
            return dict(signal=setup.get('side') if ready else 'WAIT',
                        candidate=setup.get('side', 'NONE'), symbol=setup.get('symbol'),
                        level=setup.get('level'), invalidation=setup.get('stop'),
                        checks=checks, pending=[reasons[k] for k, passed in checks.items() if not passed])

        if candles is None or candles.empty or options is None or options.empty:
            self.setup = None
            self.oi_streak = 0
            return result()
        bars = candles.copy().sort_values('date').drop_duplicates('date')
        bars = bars[(bars.date.dt.date == now.date()) &
                    (bars.date + timedelta(minutes=5) <= now)]
        if (len(bars) < self.lookback + 1 or not isfinite(float(spot)) or spot <= 0
                or now.hour < 9 or now.time() >= datetime.strptime('15:30', '%H:%M').time()):
            if len(bars) < self.lookback + 1:
                reasons['data'] = f"Need {self.lookback + 1} completed 5-minute candles today ({len(bars)} available)"
            self.setup = None
            return result()
        last = bars.iloc[-1]
        expected = now.replace(minute=(now.minute // 5) * 5, second=0, microsecond=0) - timedelta(minutes=5)
        recent = bars.tail(self.lookback + 1)
        if (last.date != expected or recent[['open', 'high', 'low', 'close']].isna().any().any()
                or any(b - a != timedelta(minutes=5) for a, b in zip(recent.date, recent.date.iloc[1:]))):
            self.setup = None
            self.oi_streak = 0
            return result()
        new_bar = self.last_bar != last.date
        self.last_bar = last.date
        if self.setup:
            s = self.setup
            sign = 1 if s['side'] == 'CE' else -1
            if (now - s['time'] > self.max_age or sign * (spot - s['level']) < -self.tolerance
                    or sign * (last.close - s['level']) < -self.tolerance
                    or (s.get('stop') is not None and sign * (spot - s['stop']) <= 0)):
                self.setup = None
                self.oi_streak = 0
        if not self.setup and new_bar:
            prior = bars.iloc[-self.lookback-1:-1]
            side = 'CE' if last.close > prior.high.max() else 'PE' if last.close < prior.low.min() else None
            if side:
                candidates = options[options.type == side].copy()
                if not candidates.empty:
                    row = candidates.loc[(candidates.strike - spot).abs().idxmin()]
                    self.setup = dict(side=side, symbol=row.symbol, strike=float(row.strike),
                                      level=float(prior.high.max() if side == 'CE' else prior.low.min()),
                                      time=last.date + timedelta(minutes=5), bar=last.date,
                                      premium=float(row.ltp), held=True, retest=False, stop=None)
                    self.oi_streak = 0
        if not self.setup:
            checks['data'] = True
            return result()
        s = self.setup
        pair = options[options.strike == s['strike']]
        if len(pair) != 2 or set(pair.type) != {'CE', 'PE'}:
            self.oi_streak = 0
            return result()
        for _, row in pair.iterrows():
            stamp = row.get('quote_time')
            try:
                stamp = datetime.fromisoformat(str(stamp))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=IST)
                age = (now - stamp).total_seconds()
                if not 0 <= age <= 90:
                    raise ValueError('stale')
                if not all(isfinite(float(row[k])) for k in ('ltp', 'oi', 'price_change', 'oi_change')) or row.ltp <= 0:
                    raise ValueError('missing')
            except (ValueError, TypeError, KeyError):
                self.setup = None
                self.oi_streak = 0
                return result()
        checks['data'] = checks['breakout'] = True
        selected = pair[pair.symbol == s['symbol']].iloc[0]
        s['held'] = s['held'] and selected.ltp >= s['premium'] * .95
        sign = 1 if s['side'] == 'CE' else -1
        if new_bar and last.date > s['bar']:
            touch = last.low <= s['level'] + self.tolerance if sign == 1 else last.high >= s['level'] - self.tolerance
            if touch and sign * (last.close - s['level']) > 0 and sign * (last.close - last.open) > 0:
                s['retest'] = True
                s['stop'] = float(last.low if sign == 1 else last.high)
        checks['breakout'] = bool(sign * (spot - s['level']) > 0)
        checks['retest'] = bool(s['retest'] and sign * (spot - s['stop']) > 0) if s['stop'] is not None else False
        checks['premium'] = bool(s['held'] and selected.ltp > s['premium'] and selected.price_change > 0)
        call = pair[pair.type == 'CE'].iloc[0]
        put = pair[pair.type == 'PE'].iloc[0]
        support = (sign * call.price_change > 0 and sign * put.price_change < 0
                   and call.oi_change != 0 and put.oi_change != 0)
        quote_key = tuple(str(row.quote_time) for _, row in pair.sort_values('type').iterrows())
        if quote_key != self.last_quotes:
            self.oi_streak = self.oi_streak + 1 if support else 0
            self.last_quotes = quote_key
        elif not support:
            self.oi_streak = 0
        checks['oi'] = self.oi_streak >= 2
        return result()


def print_entry_confirmation(report):
    print('\nENTRY CONFIRMATION (5-minute, analysis only)')
    print(f"SIGNAL: {report['signal']} | CANDIDATE: {report['candidate']} | OPTION: {report['symbol'] or '--'}")
    if report['level'] is not None:
        print(f"Breakout level: {report['level']:.2f} | Underlying invalidation: {report['invalidation'] or 'pending retest'}")
    print(' | '.join(f"{key.upper()}: {'PASS' if value else 'PENDING'}" for key, value in report['checks'].items()))
    for reason in report['pending']:
        print(f'  Pending: {reason}')

"""Paper-trading engine for the desk: V16 and Hero Zero on NIFTY (NSE) and SENSEX (BSE).

PAPER ONLY. Nothing here can place an order; fills are simulated at the live
bid/ask (or LTP when the book is empty) and logged to paper_desk/data/.

V16 (per index)
  Signals: Stage 8 report + Stage 9 vote (signals.py, real Stage 8 functions).
  Entry gates (the V14.9 core that V16 keeps):
    * NSE trading day, 09:15 to 15:00 (V16: no new entries from 15:00)
    * Stage 9 final bias BULLISH/BEARISH, CONFIRMED or STRONG, not "WITH CAUTION"
    * Stage 8 technical bias agrees, confidence MEDIUM/HIGH, quality MODERATE/STRONG
    * one open V16 trade per index; 15 min cooldown after a loss; the same
      contract not re-entered within 15 min; a stopped-out contract is banned
      for the day; lock after 2 losses in a row or -2R for the day
    * contract: nearest expiry, CE for bullish / PE for bearish, premium
      110-220 within 200 points of spot, best OI score (V14.9 selector formula)
  Not included from the full engine: the spike/breakout, momentum and
  structure gates of NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py.
  Exits: the repo's v16_rules.py (stop 1R, locks at 1R/1.6R, trail from 2R,
  20-min stagnation), target 2.4R/2.8R, force exit 15:25.
SENSEX uses the NIFTY point settings x3 (premium band, risk clamps, target
clamps, search distance), because SENSEX is about 3.3x NIFTY. That scaling is
not backtested.

Hero Zero (per index, expiry day of that index only)
  Gates: the repo's HeroZeroStrategy.evaluate_entry (actual expiry day,
  14:00-15:20, PCR + Stage 8 points agree, technical/confirmation/
  confidence/quality/volume momentum). Premium 5-25 (SENSEX 15-75),
  stop 50% of premium, target 3R, exit 15:25.
"""
from __future__ import annotations

import json
import math
import sys
import threading
import time
import traceback
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from feed import IST, ROOT, stage8  # noqa: F401  (stage8 import puts V16 scripts on sys.path)
import v16_rules  # noqa: E402
import hero_zero_strategy as hz  # noqa: E402
from signals import IndexSignals  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent / "data"
HOLIDAYS_FILE = ROOT / "V16_ENGINE" / "market_holidays.json"

DEFAULTS = dict(
    capital=30000.0,
    risk_pct=0.03,          # rupee risk budget per trade, share of equity
    max_risk_pct=0.06,      # skip a trade whose 1-lot risk is above this
    strategies={"V16_NIFTY": True, "V16_SENSEX": True, "HZ_NIFTY": True, "HZ_SENSEX": True},
)
SCALE = {"NIFTY": 1.0, "SENSEX": 3.0}
V16_PREMIUM = (110.0, 220.0)       # production_config.json contracts
V16_SEARCH_POINTS = 200.0
HZ_PREMIUM = (5.0, 25.0)
HZ_STOP_PCT, HZ_TARGET_R = 0.50, 3.0
ENTRY_START = (9, 15)
FORCE_EXIT = (15, 25)
MARKET_CLOSE = (15, 30)
LOSS_COOLDOWN_S = 900
CONTRACT_COOLDOWN_S = 900
MAX_LOSSES_IN_ROW = 2
DAILY_LOSS_R = 2.0
SIGNAL_EVERY_S = 30
MONITOR_EVERY_S = 4

IST_ = IST  # v16_rules reads IST from this module


def normalize_label(value):  # used by v16_rules via this module
    return str(value or "").strip().upper()


def load_holidays():
    try:
        data = json.loads(HOLIDAYS_FILE.read_text(encoding="utf-8"))
        return {h["date"] for h in data.get("holidays", []) if isinstance(h, dict)}
    except (OSError, ValueError):
        return set()


def is_trading_day(day, holidays):
    return day.weekday() < 5 and day.isoformat() not in holidays


def px(value):
    """A usable positive price, or None (empty book cells arrive as None/NaN/0)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 and not math.isnan(v) else None


def charges(exchange, buy_value, sell_value):
    """Approximate Zerodha F&O option charges for one round trip (rupees)."""
    turnover = buy_value + sell_value
    brokerage = 40.0 if turnover > 0 else 0.0
    stt = 0.001 * sell_value
    txn = (0.0003503 if exchange == "NFO" else 0.000325) * turnover
    sebi = turnover * 10 / 1e7
    gst = 0.18 * (brokerage + txn + sebi)
    stamp = 0.00003 * buy_value
    return round(brokerage + stt + txn + sebi + gst + stamp, 2)


@dataclass
class Position:
    """One paper trade. Attribute names match what v16_rules.py expects."""
    trade_id: str
    strategy: str              # V16 or HERO_ZERO
    index: str
    exchange: str
    option_symbol: str
    option_type: str
    option_strike: int
    expiry: str
    lots: int
    lot_size: int
    entry_price: float
    entry_time: str
    stop_loss: float
    target: float
    v14_initial_risk_points: float
    v14_emergency_sl: float | None = None
    v14_sl_noise_buffer: float = 0.0
    v14_peak_option: float = 0.0
    v14_tier1_active: bool = False
    v14_tier2_active: bool = False
    v14_trailing_active: bool = False
    v14_breakeven_active: bool = False
    v14_trailing_sl: float | None = None
    entry_mode: str = "NORMAL"
    v16_expiry_day: bool = False
    signal: str = ""
    ltp: float = 0.0
    position: str = "LONG"
    events: list = field(default_factory=list)

    # ---- hooks used by v16_rules ----
    @property
    def current_trade_id(self):
        return self.trade_id

    @property
    def option_expiry_date(self):
        return date.fromisoformat(self.expiry)

    @property
    def trade_entry_date(self):
        return datetime.fromisoformat(self.entry_time).date()

    def _now(self):
        return datetime.now(IST).strftime("%H:%M:%S")

    def _parse_timestamp(self, value):
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    def _v14_should_notify_trailing(self, new_sl, reason):
        return True

    def _v14_mark_trailing_notified(self, new_sl):
        pass

    @property
    def telegram_gui(self):
        pos = self

        class _Recorder:
            def trailing_sl_update(self, data):
                pos.events.append(dict(time=datetime.now(IST).strftime("%H:%M:%S"),
                                       text=f"{data['reason'].replace('_', ' ').title()}: stop to "
                                            f"{data['new_stop_loss']:.2f}"))
        return _Recorder()

    @property
    def qty(self):
        return self.lots * self.lot_size

    def public(self):
        d = {k: v for k, v in asdict(self).items()}
        d["qty"] = self.qty
        d["live_sl"] = self.v14_trailing_sl if self.v14_trailing_sl is not None else self.stop_loss
        d["unrealized"] = round((self.ltp - self.entry_price) * self.qty, 2)
        return d


def setup_v16_risk(pos: Position, premium, report, scale):
    """NIFTY: the repo's v16_rules.setup_risk itself. SENSEX: the same formula with
    the point clamps multiplied by `scale` (untested scaling)."""
    if scale == 1.0:
        v16_rules.setup_risk(pos, premium, report)
        pos.v14_peak_option = premium
        return
    r = v16_rules
    expiry_day = pos.option_expiry_date == pos.trade_entry_date
    if expiry_day:
        risk = max(r.EXPIRY_RISK_MIN * scale, min(r.EXPIRY_RISK_MAX * scale, premium * r.EXPIRY_RISK_PCT))
    else:
        risk = max(r.NORMAL_RISK_MIN * scale, min(r.NORMAL_RISK_MAX * scale, premium * r.NORMAL_RISK_PCT))
    strong = (normalize_label(report.get("confidence")) == "HIGH"
              and normalize_label(report.get("signal_quality")) == "STRONG")
    target = max(r.TARGET_MIN * scale, min(r.TARGET_MAX * scale,
                                           risk * (r.STRONG_TARGET_R if strong else r.TARGET_R)))
    pos.v14_initial_risk_points = risk
    pos.stop_loss = premium - risk
    pos.v14_emergency_sl = premium - risk * r.EMERGENCY_R
    pos.target = premium + target
    pos.v14_sl_noise_buffer = risk * r.NOISE_R
    pos.v14_peak_option = premium


class IndexSession:
    """Per-index daily counters (V14.9 session protections)."""

    def __init__(self):
        self.losses_in_row = 0
        self.day_r = 0.0
        self.locked = None
        self.last_loss_exit = None
        self.last_entry_by_contract = {}
        self.banned = set()
        self.hero = hz.HeroZeroStrategy()


class PaperDesk:
    def __init__(self, feed, mode="LIVE", clock_gates=True, settings_file=None):
        self.feed, self.mode, self.clock_gates = feed, mode, clock_gates
        self.dir = DATA_DIR / mode.lower()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.settings_file = settings_file or (self.dir / "settings.json")
        self.settings = self._load_settings()
        self.lock = threading.RLock()
        self.positions: list[Position] = []
        self.trades: list[dict] = []
        self.events = deque(maxlen=250)
        self.equity_curve = []
        self.setups, self.signals, self.sessions = {}, {}, {}
        self.reports = {}
        self.day = None
        self.running = False
        self.status_text = "Stopped"
        self.last_signal = {}
        self.last_monitor = 0.0
        self.last_snapshot_closed = 0.0
        self.holidays = load_holidays()
        self.thread = None
        self._load_state()

    # ---------------- persistence ----------------
    def _load_settings(self):
        s = json.loads(json.dumps(DEFAULTS))
        try:
            saved = json.loads(Path(self.settings_file).read_text(encoding="utf-8"))
            s.update({k: v for k, v in saved.items() if k in s and k != "strategies"})
            s["strategies"].update(saved.get("strategies", {}))
        except (OSError, ValueError):
            pass
        return s

    def save_settings(self):
        Path(self.settings_file).write_text(json.dumps(self.settings, indent=1), encoding="utf-8")

    def _trades_file(self):
        return self.dir / "trades.jsonl"

    def _state_file(self):
        return self.dir / "state.json"

    def _load_state(self):
        try:
            for line in self._trades_file().read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.trades.append(json.loads(line))
        except OSError:
            pass
        try:
            st = json.loads(self._state_file().read_text(encoding="utf-8"))
            self.positions = [Position(**{k: v for k, v in p.items() if k in Position.__dataclass_fields__})
                              for p in st.get("positions", [])]
            self.equity_curve = st.get("equity_curve", [])
            if self.mode == "SIMULATED" and self.positions:
                # The simulator starts a new price path each run, so old simulated
                # positions cannot be priced fairly: drop them (no P&L booked).
                self.positions = []
                self.log("Open simulated positions from the last run were dropped (new price path)", "warn")
        except (OSError, ValueError, TypeError):
            pass

    def _save_state(self):
        st = dict(positions=[asdict(p) for p in self.positions], equity_curve=self.equity_curve[-2000:])
        tmp = self._state_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(st), encoding="utf-8")
        tmp.replace(self._state_file())

    def reset(self):
        """Start the paper account again from the configured capital."""
        with self.lock:
            self.positions, self.trades, self.equity_curve = [], [], []
            for f in (self._trades_file(), self._state_file()):
                f.unlink(missing_ok=True)
            self.sessions = {}
            self.log("Paper account reset to ₹{:,.0f}".format(self.settings["capital"]), "info")

    # ---------------- accounting ----------------
    def realized(self):
        return round(sum(t["net_pnl"] for t in self.trades), 2)

    def invested(self):
        return sum(p.entry_price * p.qty for p in self.positions)

    def unrealized(self):
        return round(sum((p.ltp - p.entry_price) * p.qty for p in self.positions), 2)

    def cash(self):
        return self.settings["capital"] + self.realized() - self.invested()

    def equity(self):
        return round(self.settings["capital"] + self.realized() + self.unrealized(), 2)

    def log(self, text, kind="info", index=None):
        self.events.appendleft(dict(time=datetime.now(IST).strftime("%H:%M:%S"),
                                    text=text, kind=kind, index=index))

    def session(self, name):
        if name not in self.sessions:
            self.sessions[name] = IndexSession()
        return self.sessions[name]

    # ---------------- day setup ----------------
    def _new_day(self, today):
        self.day = today
        for pos in list(self.positions):   # paper trades never carry overnight
            if pos.trade_entry_date < today:
                self._close(pos, None, pos.ltp or pos.entry_price, "STALE_PREVIOUS_DAY_LAST_PRICE",
                            datetime.now(IST))
        self.sessions = {}
        self.setups, self.signals = {}, {}
        for name in ("NIFTY", "SENSEX"):
            try:
                setup = self.feed.setup(name, today)
                if setup.expiry is None:
                    self.log(f"{name}: no option contracts found", "warn", name)
                    continue
                self.setups[name] = setup
                self.signals[name] = IndexSignals(setup, self.feed)
                self.log(f"{name}: expiry {setup.expiry}, lot {setup.lot_size}"
                         f"{' — EXPIRY DAY' if setup.expiry == today else ''}", "info", name)
            except Exception as exc:
                self.log(f"{name} setup failed: {type(exc).__name__}: {str(exc)[:100]}", "error", name)

    # ---------------- sizing ----------------
    def lots_for(self, premium, risk_points, lot_size):
        if lot_size <= 0 or premium <= 0:
            return 0, "no lot size"
        cost = premium * lot_size
        affordable = int(self.cash() // cost)
        if affordable < 1:
            return 0, f"1 lot costs ₹{cost:,.0f}, cash ₹{self.cash():,.0f}"
        equity = self.equity()
        risk_lot = risk_points * lot_size
        if risk_lot > equity * self.settings["max_risk_pct"]:
            return 0, f"1-lot risk ₹{risk_lot:,.0f} above {self.settings['max_risk_pct']:.0%} of equity"
        by_risk = max(1, int(equity * self.settings["risk_pct"] // risk_lot)) if risk_lot > 0 else 1
        return min(affordable, by_risk), ""

    # ---------------- entries ----------------
    def _time_ok(self, now, start, end):
        if not self.clock_gates:
            return True
        return is_trading_day(now.date(), self.holidays) and start <= (now.hour, now.minute) < end

    def _contract(self, name, kind, lo, hi, search, spot, skip=()):
        chain = self.signals[name].chain
        if chain is None or chain.empty:
            return None
        c = chain[(chain["type"] == kind) & (chain["ltp"] >= lo) & (chain["ltp"] <= hi)
                  & ((chain["strike"] - spot).abs() <= search)
                  & ~chain["strike"].astype(int).isin(list(skip))].copy()
        if c.empty:
            return None
        oi_change = c["oi_change"] if "oi_change" in c else 0
        # V14.9 selector score: OI change, OI, then proximity to spot.
        c["score"] = (oi_change * 0.6) + (c["oi"] * 0.00001) - ((c["strike"] - spot).abs() * 0.01)
        return c.sort_values("score", ascending=False).iloc[0]

    def _open(self, name, strategy, row, report, now, mode="NORMAL", hz_stop=None, hz_target=None):
        setup = self.setups[name]
        fill = px(row.get("ask")) or float(row["ltp"])
        pos = Position(trade_id=f"{now:%Y%m%d-%H%M%S}-{name[:1]}{strategy[:2]}", strategy=strategy,
                       index=name, exchange=setup.exchange, option_symbol=row["symbol"],
                       option_type=row["type"], option_strike=int(row["strike"]), expiry=str(setup.expiry),
                       lots=0, lot_size=setup.lot_size, entry_price=fill, entry_time=now.isoformat(),
                       stop_loss=0.0, target=0.0, v14_initial_risk_points=0.0, entry_mode=mode,
                       signal=f"{report.get('final_bias')} {report.get('bias_consistency')} | "
                              f"{report.get('confidence')}/{report.get('signal_quality')} | PCR {report.get('pcr')}",
                       ltp=float(row["ltp"]))
        if strategy == "V16":
            setup_v16_risk(pos, fill, report, SCALE[name])
        else:
            pos.v14_initial_risk_points = fill * HZ_STOP_PCT
            pos.stop_loss, pos.target = hz_stop, hz_target
            pos.v14_peak_option = fill
        lots, why = self.lots_for(fill, pos.v14_initial_risk_points, setup.lot_size)
        if lots < 1:
            self.log(f"{name} {strategy} {row['symbol']} skipped: {why}", "warn", name)
            return None
        pos.lots = lots
        self.positions.append(pos)
        self.session(name).last_entry_by_contract[(row["type"], int(row["strike"]))] = now
        self.log(f"BUY {lots}×{setup.lot_size} {row['symbol']} @ {fill:.2f} | SL {pos.stop_loss:.2f} "
                 f"| T {pos.target:.2f} [{strategy}]", "entry", name)
        self._save_state()
        return pos

    def _v16_entry(self, name, report, now):
        if not self.settings["strategies"].get(f"V16_{name}"):
            return
        if not self._time_ok(now, ENTRY_START, v16_rules.ENTRY_END):
            return
        if any(p.index == name and p.strategy == "V16" for p in self.positions):
            return
        ses = self.session(name)
        if ses.locked:
            return
        if ses.last_loss_exit and (now - ses.last_loss_exit).total_seconds() < LOSS_COOLDOWN_S:
            return
        bias = report.get("final_bias")
        if bias not in ("BULLISH", "BEARISH"):
            return
        if report.get("bias_consistency") not in ("CONFIRMED", "STRONG"):
            return
        if normalize_label(report.get("technical_bias")) != bias:
            return
        if report.get("confidence") not in ("MEDIUM", "HIGH"):
            return
        if report.get("signal_quality") not in ("MODERATE", "STRONG"):
            return
        sc = SCALE[name]
        kind = "CE" if bias == "BULLISH" else "PE"
        # Stopped-out contracts are banned for the day; any contract re-entry waits 15 minutes.
        skip = {s for k, s in ses.banned if k == kind}
        skip |= {s for (k, s), t in ses.last_entry_by_contract.items()
                 if k == kind and (now - t).total_seconds() < CONTRACT_COOLDOWN_S}
        row = self._contract(name, kind, V16_PREMIUM[0] * sc, V16_PREMIUM[1] * sc,
                             V16_SEARCH_POINTS * sc, report["spot"], skip)
        if row is None:
            key = (name, bias, now.strftime("%H:%M"))
            if getattr(self, "_last_nocontract", None) != key[:2]:
                self._last_nocontract = key[:2]
                self.log(f"{name} V16 {bias}: no usable {kind} priced "
                         f"{V16_PREMIUM[0]*sc:.0f}-{V16_PREMIUM[1]*sc:.0f}", "warn", name)
            return
        self._last_nocontract = None
        self._open(name, "V16", row, report, now)

    def _hz_entry(self, name, report, now):
        if not self.settings["strategies"].get(f"HZ_{name}"):
            return
        if any(p.index == name and p.strategy == "HERO_ZERO" for p in self.positions):
            return
        setup = self.setups[name]
        ses = self.session(name)
        bias = report.get("aggregated_bias")
        check_now = now if self.clock_gates else now.replace(hour=14, minute=30)
        ok, why = ses.hero.evaluate_entry(report, bias, setup.expiry if self.clock_gates else now.date(),
                                          check_now)
        if not ok:
            return
        sc = SCALE[name]
        kind = "CE" if bias == "BULLISH" else "PE"
        chain = self.signals[name].chain
        c = chain[(chain["type"] == kind) & (chain["ltp"] >= HZ_PREMIUM[0] * sc)
                  & (chain["ltp"] <= HZ_PREMIUM[1] * sc)]
        if c.empty:
            self.log(f"{name} Hero Zero {bias}: no {kind} priced {HZ_PREMIUM[0]*sc:.0f}-{HZ_PREMIUM[1]*sc:.0f}",
                     "warn", name)
            return
        row = c.iloc[(c["strike"] - report["spot"]).abs().argsort()].iloc[0]
        fill = px(row.get("ask")) or float(row["ltp"])
        risk = fill * HZ_STOP_PCT
        self._open(name, "HERO_ZERO", row, report, now, mode="HERO_ZERO",
                   hz_stop=fill - risk, hz_target=fill + HZ_TARGET_R * risk)

    # ---------------- exits ----------------
    def _close(self, pos: Position, bid, ltp, reason, now):
        fill = px(bid) or float(ltp)
        buy_v, sell_v = pos.entry_price * pos.qty, fill * pos.qty
        cost = charges(pos.exchange, buy_v, sell_v)
        gross = round(sell_v - buy_v, 2)
        points = fill - pos.entry_price
        r = points / pos.v14_initial_risk_points if pos.v14_initial_risk_points else 0.0
        trade = dict(id=pos.trade_id, mode=self.mode, strategy=pos.strategy, index=pos.index,
                     symbol=pos.option_symbol, type=pos.option_type, strike=pos.option_strike,
                     expiry=pos.expiry, lots=pos.lots, qty=pos.qty, entry_time=pos.entry_time,
                     entry=round(pos.entry_price, 2), exit_time=now.isoformat(), exit=round(fill, 2),
                     reason=reason, points=round(points, 2), r=round(r, 2), gross_pnl=gross,
                     charges=cost, net_pnl=round(gross - cost, 2), signal=pos.signal)
        self.positions.remove(pos)
        self.trades.append(trade)
        with self._trades_file().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(trade) + "\n")
        ses = self.session(pos.index)
        if pos.strategy == "V16":
            ses.day_r += r
            if trade["net_pnl"] < 0:
                ses.losses_in_row += 1
                ses.last_loss_exit = now
                ses.banned.add((pos.option_type, pos.option_strike))
            else:
                ses.losses_in_row = 0
            if ses.losses_in_row >= MAX_LOSSES_IN_ROW:
                ses.locked = "2 losses in a row"
            elif ses.day_r <= -DAILY_LOSS_R:
                ses.locked = "daily loss -2R"
            if ses.locked:
                self.log(f"{pos.index} V16 locked for today: {ses.locked}", "warn", pos.index)
        self.log(f"SELL {pos.option_symbol} @ {fill:.2f} | {reason} | net ₹{trade['net_pnl']:,.0f}",
                 "win" if trade["net_pnl"] >= 0 else "loss", pos.index)
        self._save_state()
        return trade

    def exit_reason(self, pos: Position, ltp, now):
        if self.clock_gates and (now.hour, now.minute) >= FORCE_EXIT:
            return "FORCE_EXIT_1525"
        if ltp >= pos.target:
            return "TARGET"
        if pos.strategy == "V16":
            hit, reason = v16_rules.should_exit(pos, ltp, None, None, now)
            return reason if hit else None
        pos.v14_peak_option = max(pos.v14_peak_option, ltp)
        return "HERO_ZERO_STOP" if ltp <= pos.stop_loss else None

    def monitor(self, now):
        if not self.positions:
            return
        quotes = self.feed.option_quotes([(p.exchange, p.option_symbol) for p in self.positions])
        for pos in list(self.positions):
            q = quotes.get(pos.option_symbol)
            if not q or not q[0]:
                continue
            ltp, bid, _ = q
            pos.ltp = ltp
            reason = self.exit_reason(pos, ltp, now)
            if reason:
                self._close(pos, bid, ltp, reason, now)
        self._save_state()

    def close_all(self, reason="MANUAL_CLOSE"):
        with self.lock:
            now = datetime.now(IST)
            quotes = self.feed.option_quotes([(p.exchange, p.option_symbol) for p in self.positions])
            for pos in list(self.positions):
                ltp, bid, _ = quotes.get(pos.option_symbol, (pos.ltp, None, None))
                self._close(pos, bid, ltp or pos.ltp, reason, now)

    # ---------------- main loop ----------------
    def step(self, now=None):
        """One engine tick. Returns a short status string."""
        now = now or datetime.now(IST)
        with self.lock:
            if self.clock_gates and not is_trading_day(now.date(), self.holidays):
                return "Market closed today (weekend or NSE holiday)"
            if self.day != now.date() or not self.setups:
                self._new_day(now.date())
            if not self.setups:
                return "No contracts loaded"
            hm = (now.hour, now.minute)
            in_session = (not self.clock_gates) or ((9, 15) <= hm < MARKET_CLOSE)
            if not in_session:
                if time.monotonic() - self.last_snapshot_closed > 300:
                    self.last_snapshot_closed = time.monotonic()
                    for name, sig in self.signals.items():
                        try:
                            sig.cycle(now)
                            self.reports[name] = sig.report
                        except Exception as exc:
                            self.log(f"{name} snapshot failed: {type(exc).__name__}", "error", name)
                return "Market closed — showing last traded values, no paper trades"
            if time.monotonic() - self.last_monitor >= MONITOR_EVERY_S:
                self.last_monitor = time.monotonic()
                try:
                    self.monitor(now)
                except Exception as exc:
                    self.log(f"Price check failed: {type(exc).__name__}: {str(exc)[:80]}", "error")
            for name, sig in self.signals.items():
                if time.monotonic() - self.last_signal.get(name, 0) < SIGNAL_EVERY_S:
                    continue
                self.last_signal[name] = time.monotonic()
                try:
                    report = sig.cycle(now)
                except Exception as exc:
                    sig.window.clear()   # Stage 9: a missing cycle restarts the window
                    self.log(f"{name} signal cycle failed: {type(exc).__name__}: {str(exc)[:80]}", "error", name)
                    continue
                self.reports[name] = report
                self._v16_entry(name, report, now)
                self._hz_entry(name, report, now)
            if not self.equity_curve or now.timestamp() - self.equity_curve[-1][0] >= 30:
                self.equity_curve.append([now.timestamp(), self.equity()])
            return f"Running on {'live Kite' if self.mode == 'LIVE' else 'simulated'} data — {len(self.positions)} open paper position(s)"

    def _loop(self):
        while self.running:
            try:
                self.status_text = self.step()
            except Exception as exc:
                self.status_text = f"Engine error: {type(exc).__name__}"
                self.log(f"Engine error: {type(exc).__name__}: {str(exc)[:120]}", "error")
                traceback.print_exc()
                time.sleep(5)
            time.sleep(1)

    def start(self):
        if self.running:
            return
        self.running = True
        self.status_text = "Starting"
        self.thread = threading.Thread(target=self._loop, daemon=True, name=f"desk-{self.mode}")
        self.thread.start()
        self.log(f"Paper engine started ({self.mode} data)", "info")

    def stop(self):
        self.running = False
        self.status_text = "Stopped"
        self.log("Paper engine stopped (open paper trades are kept)", "info")

    # ---------------- UI snapshot ----------------
    def snapshot(self):
        with self.lock:
            closed = self.trades
            today = datetime.now(IST).date().isoformat()
            today_trades = [t for t in closed if t["exit_time"][:10] == today]
            wins = [t for t in closed if t["net_pnl"] > 0]
            chains = {}
            for name, sig in self.signals.items():
                ch = sig.chain
                if ch is not None and not ch.empty:
                    chains[name] = ch.drop(columns=[c for c in ("quote_time",) if c in ch]) \
                        .sort_values(["strike", "type"]).to_dict("records")
            return dict(
                mode=self.mode, running=self.running, status=self.status_text,
                time=datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                settings=self.settings,
                account=dict(capital=self.settings["capital"], equity=self.equity(), cash=round(self.cash(), 2),
                             realized=self.realized(), unrealized=self.unrealized(),
                             today_pnl=round(sum(t["net_pnl"] for t in today_trades) + self.unrealized(), 2),
                             trades=len(closed), wins=len(wins),
                             win_rate=round(100 * len(wins) / len(closed), 1) if closed else None,
                             charges=round(sum(t["charges"] for t in closed), 2)),
                positions=[p.public() for p in self.positions],
                trades=closed[-200:][::-1],
                reports=self.reports,
                setups={n: dict(expiry=str(s.expiry), lot_size=s.lot_size, exchange=s.exchange, step=s.step,
                                expiry_day=(s.expiry == datetime.now(IST).date()))
                        for n, s in self.setups.items()},
                sessions={n: dict(locked=s.locked, losses_in_row=s.losses_in_row, day_r=round(s.day_r, 2))
                          for n, s in self.sessions.items()},
                chains=chains, events=list(self.events)[:120],
                equity_curve=self.equity_curve[-1500:],
            )

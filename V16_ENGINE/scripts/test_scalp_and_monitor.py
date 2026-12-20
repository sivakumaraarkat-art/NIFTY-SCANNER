"""Offline mode-selection, quote-identity and Telegram regression tests."""
import ast
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from threading import RLock
from zoneinfo import ZoneInfo
import unittest

ROOT=Path(__file__).resolve().parent
IST=ZoneInfo('Asia/Kolkata')


def methods():
    tree=ast.parse((ROOT/'NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT.py').read_text(encoding='utf-8'))
    names={'parse_float','normalize_bias','normalize_label','_v148_select_entry_mode',
           'monitor_open_position_fast'}
    ns={'datetime':datetime,'IST':IST}
    exec(compile(ast.Module(body=[n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef)
                                 and n.name in names],type_ignores=[]),'isolated','exec'),ns)
    return ns


class RegressionTests(unittest.TestCase):
    def test_scalp_routes_and_diagnostics(self):
        ns=methods(); now=datetime.now(IST)
        obj=SimpleNamespace(last_pre_spike_alert_by_direction={'DOWN':now-timedelta(minutes=2)},
                            pre_spike_direction='DOWN',pre_spike_extreme_price=22580)
        report=dict(technical_bias='BEARISH',bias_consistency='CONFIRMED',confidence='MEDIUM',
                    signal_quality='MODERATE',volume_status='HIGH',volume_ratio=1.3)
        state=dict(confirmed=False,support=22600,resistance=22620)
        select=ns['_v148_select_entry_mode']
        self.assertEqual(select(obj,report,'BEARISH',22578,state)[0],'SCALP')
        obj.last_pre_spike_alert_by_direction={}
        mode,reason=select(obj,report,'BEARISH',22578,state)
        self.assertEqual(mode,'NORMAL')
        self.assertIn('NO_WATCH_WITHIN_10_MIN',reason)
        strong=dict(report,confidence='HIGH',signal_quality='STRONG',volume_ratio=1.6)
        self.assertEqual(select(obj,strong,'BEARISH',22590,dict(state,confirmed=True))[0],'SCALP')
        mode,reason=select(obj,strong,'BEARISH',22570,dict(state,confirmed=True))
        self.assertEqual(mode,'NORMAL')
        self.assertIn('BREAKOUT_EXTENSION_NOT_0_TO_18',reason)

    def test_future_watch_is_not_fresh(self):
        ns=methods()
        obj=SimpleNamespace(last_pre_spike_alert_by_direction={'DOWN':datetime.now(IST)+timedelta(minutes=2)},
                            pre_spike_direction='DOWN',pre_spike_extreme_price=100)
        r=dict(technical_bias='BEARISH',bias_consistency='CONFIRMED',confidence='MEDIUM',
               signal_quality='MODERATE',volume_status='HIGH',volume_ratio=1.3)
        self.assertEqual(ns['_v148_select_entry_mode'](obj,r,'BEARISH',99,{'confirmed':False})[0],'NORMAL')

    def monitor_object(self):
        return SimpleNamespace(position_lock=RLock(),position='LONG',option_strike=22550,
            option_type='PE',last_option_check_time=None,option_check_interval_seconds=4,
            stop_loss=130,target=160,current_trade_id='A',option_expiry_date='2026-10-19',
            last_report_snapshot={},_now=lambda:'2026-10-15 10:00:00',
            _v11_update_nifty_structure=lambda *a:None,
            _on_option_price_ok=lambda *a:None,_on_option_price_missing=lambda *a:None,
            _save_trade_state=lambda *a,**k:None)

    def test_quote_for_replaced_trade_is_discarded(self):
        ns=methods(); obj=self.monitor_object(); seen=[]
        def quote(client,strike,typ,expiry=None):
            seen.append(expiry)
            obj.current_trade_id='B'
            return 'SYMBOL',140
        ns['get_option_ltp']=quote
        ns['get_nifty_spot_ltp']=lambda client:22580
        obj._v14_should_exit=lambda *a,**k:self.fail('Stale quote evaluated')
        self.assertFalse(ns['monitor_open_position_fast'](obj,object()))
        self.assertEqual(seen,['2026-10-19'])
        self.assertFalse(hasattr(obj,'last_option_ltp'))

    def test_exit_uses_observed_price_not_stop_level(self):
        ns=methods();obj=self.monitor_object();closed=[]
        ns['get_option_ltp']=lambda *a,**k:('SYMBOL',132.5)
        ns['get_nifty_spot_ltp']=lambda client:22580
        obj._v14_should_exit=lambda *a,**k:(True,'V14_PROFIT_LOCK')
        def close(price,reason,report):
            closed.append((price,reason));return 'done'
        obj.close_active_position=close
        self.assertTrue(ns['monitor_open_position_fast'](obj,object()))
        self.assertEqual(closed,[(132.5,'V14_PROFIT_LOCK')])

    def test_telegram_scalp_and_honest_exit(self):
        import telegram_gui
        # Avoid constructor credential lookup and replace send with capture.
        gui=object.__new__(telegram_gui.TelegramGUI)
        messages=[];gui.send=lambda message:messages.append(message)
        gui.paper_entry(dict(option_type='PE',strike=22550,entry_mode='SCALP',
                             entry_price=140,target=156,stop_loss=132))
        self.assertIn('SCALP',messages[-1])
        gui.trade_exit(dict(reason='V14_PROFIT_LOCK',entry_price=140,exit_price=139,pnl=-1))
        self.assertNotIn('Closed in profit',messages[-1])
        self.assertNotIn('Database synced',messages[-1])

    def test_timedelta_import_present(self):
        tree=ast.parse((ROOT/'index_oi_scanner_stage8.py').read_text(encoding='utf-8'))
        self.assertTrue(any(isinstance(n,ast.ImportFrom) and n.module=='datetime'
                            and any(a.name=='timedelta' for a in n.names) for n in tree.body))


if __name__=='__main__': unittest.main()

"""Backtest that calls the live functions: strong_calm_plan.select/finish, rank_trade_candidates, fit_to_capital, evaluate_swing_exit."""
from ten import *
from collections import defaultdict
from types import SimpleNamespace
from trade_selection import strong_calm_plan as L
from trade_selection.swing_candidate_ranker import rank_trade_candidates
from trade_selection.swing_scan_limits import fit_to_capital
import importlib.util,os
# The live VM exit checker differs from the repo's (it stops on touch): set SWING_MONITOR_FILE to a copy of it to repeat the report.
sp=importlib.util.spec_from_file_location('vm_mon',os.getenv('SWING_MONITOR_FILE') or P/'src/scanners/swing_trade_exit_monitor.py');MON=importlib.util.module_from_spec(sp);sp.loader.exec_module(MON)
D='D:/NiftyScanner/backtest_data_local/';SETS={'old':('old.pkl',D+'nse_eod_2010'),'new':('panel.pkl',D+'nse_eod_10y')}
SET=SimpleNamespace(initial_capital=100000,risk_per_trade=.01,minimum_candidate_score=80,minimum_stock_price=20,maximum_stock_price=999999,max_position_fraction=.35)
def init(w):
    global F,G
    B.DATA=Path(SETS[w][1]);F=B.load('NSE');G={k:v for k,v in pd.read_pickle(SETS[w][0])[['date','sym','i','entry']].groupby('date')}
def pick(m):
    data,q={},{}
    for r in G[m].itertuples():
        d,b,_=F[r.sym];lo=np.searchsorted(d,np.datetime64(m,'D')-np.timedelta64(400,'D'))
        data[r.sym]=pd.DataFrame(b[lo:r.i+1],columns=['open','high','low','close','volume']).assign(date=d[lo:r.i+1]);q[r.sym]=dict(open=r.entry,ltp=r.entry)
    with contextlib.redirect_stdout(io.StringIO()):
        c=rank_trade_candidates(L.select(data,q,pd.Timestamp(m).date()),SET)
    return m,L.finish([x for x in c if x['quantity']>0])
def leave(sym,m,e,sl):
    d,b,_=F[sym];i=int(np.searchsorted(d,np.datetime64(m,'D')));t=dict(symbol=sym,entry_price=e,stop_loss=sl,target_1=None,target_2=None,plan=L.PLAN,max_holding_days=10,entry_date='x')
    for k in range(i,len(d)):
        el=int(np.busday_count(d[i],d[k]));MON.calculate_trading_days_elapsed=lambda *_:el
        o,h,l,c,_=b[k];ok,px,why=MON.evaluate_swing_exit(t,dict(ltp=c,open=o,high=h,low=l),False)
        if ok:return d[k],px,'STOP' if 'STOP' in why else 'DAY 10' if 'TIME' in why else why
    return d[-1],b[-1,3],'OPEN'
def main(w):
    global F
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as sec
    init(w);ms=sorted(G);out=[];op=[]
    with ProcessPoolExecutor(5,initializer=init,initargs=(w,)) as ex:C=dict(ex.map(pick,ms,chunksize=10))
    for m in ms:
        M=np.datetime64(m,'D');op=[t for t in op if t['exit_date']>=M];n=defaultdict(int);keep=[]
        for c in C[m]:
            s=sec(c['symbol'])
            if s and n[s]>=2:continue
            if s:n[s]+=1
            keep.append(c)
        held={t['symbol'] for t in op};fit,_=fit_to_capital([c for c in keep if c['symbol'] not in held],op,100000)
        for c in fit:
            e,sl=round(c['entry'],2),round(c['stop_loss'],2);xd,px,why=leave(c['symbol'],m,e,sl)
            t=dict(symbol=c['symbol'],date=M,exit_date=xd,entry_price=e,quantity=c['quantity'],exit=px,why=why);op.append(t);out.append(t)
    return out
def cost(T,k):return [{**t,'net':t['quantity']*(t['exit']-t['entry_price']-k*t['entry_price']),'ret':100*(t['exit']/t['entry_price']-1-k)} for t in T]
if __name__=='__main__':
    t0=time.time();w=sys.argv[1];pickle.dump(main(w),open(f'live_{w}.pkl','wb'));print(w,round(time.time()-t0),'s')

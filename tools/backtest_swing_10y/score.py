"""Candidate scores. Every input is a 0-1 rank among that Monday's 100 most-traded stocks, known at Monday's open."""
from ten import *
import random
UP={'strength':['d200','r120x20','smooth','hi250']}
def score(P,kind):
    rk=lambda f:P.groupby('date')[f].rank(pct=True).fillna(.5)
    s=sum(rk(f) for f in UP['strength'])/4
    if kind=='strength':return s
    if kind=='strength+gap':return (2*s+(1-rk('gap')))/3
    if kind=='strength+gap+calm':return (2*s+(1-rk('gap'))+(1-rk('atrp')))/4
    raise KeyError(kind)
def pool(P,name):
    if name=='setups':return P.setup
    if name=='uptrend':return (P.d50>0)&(P.d200>0)
    return pd.Series(True,index=P.index)
def signals(P,s,mask,skip_weak,top=10):
    Q=P.assign(s=s)[mask&~(P.weak&skip_weak)];Q=Q.sort_values(['date','s'],ascending=[True,False]).groupby('date').head(top);out={}
    for r in Q.itertuples():
        out.setdefault(np.datetime64(r.date,'D'),[]).append((r.i,dict(symbol=r.sym,setup='NEW',score=90+r.s,entry=r.entry,stop_loss=r.sl,atr=(r.atrp*r.entry/(1+r.gap)),high_20d=None)))
    return out
KINDS=['strength','strength+gap','strength+gap+calm'];POOLS=['setups','uptrend','all'];WEAK=[True,False]
def init(panel):
    global F,T,P,M,sec
    F=B.load('NSE');_,_,M,T=pickle.load(open('sig.pkl','rb'));P=pd.read_pickle(panel);d=set(P.date.values.astype('datetime64[D]'));M=np.array([m for m in M if m in d])
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as z
    sec=z
def run(j):
    k,p,w,seed,cost=j
    s=score(P,k) if k!='random' else pd.Series(np.random.default_rng(seed).random(len(P)),index=P.index)
    return j,B.simulate(F,signals(P,s,pool(P,p),w),M,T,sec,weak_rule=False,cost=cost)

"""Whole-portfolio test of the 10-day plan: strong+calm score, wider ATR stop, no fixed target. Live money rules (B.simulate)."""
from score import *
import score as SC
_old=B.exit_trade
def no_target(d,b,i,e,sl,t1,t2,tf=False):return _old(d,b,i,e,sl,e*99,e*99,tf)
def runp(j):
    kind,stop,tgt,weak,top,seed,cost=j;P=SC.P;a=P.atrp*P.entry/(1+P.gap)
    Q=P.assign(sl=np.maximum(P.entry-stop*a,P.entry*.8))
    s=score(P,kind) if kind!='random' else pd.Series(np.random.default_rng(seed).random(len(P)),index=P.index)
    B.exit_trade=_old if tgt else no_target
    try:return j,B.simulate(SC.F,signals(Q,s,pool(Q,'all'),weak,top),SC.M,SC.T,SC.sec,weak_rule=False,cost=cost)
    finally:B.exit_trade=_old
K='strength+gap+calm'
if __name__=='__main__':
    t0=time.time();J=[(K,s,g,w,n,0,.0045) for s in(1.5,2.5,3.5) for g in(True,False) for w in(True,False) for n in(3,10)]+[('random',s,False,w,10,i,.0045) for s in(2.5,3.5) for w in(True,False) for i in range(20)]
    with ProcessPoolExecutor(5,initializer=init,initargs=('train.pkl',)) as ex:R=list(ex.map(runp,J,chunksize=2))
    rows=[]
    for j,t in R:
        a,b,c=(B.stats([x for x in t if f(str(x['date']))]) for f in (lambda d:1,lambda d:d<'2019-07',lambda d:d>='2019-07'))
        rows.append((j[0][:8],j[1],'target' if j[2] else 'none','skip' if j[3] else 'any',j[4],a['n'],a['win'],a['pf'],b['pf'],c['pf'],min(b['pf'],c['pf']),a['net'],a['dd']))
    D=pd.DataFrame(rows,columns='score stop target weak top n win PF h1 h2 worst net fall'.split())
    print(D[D.score!='random'].sort_values('worst',ascending=False).round(2).to_string(index=False));print(D[D.score=='random'].groupby(['stop','weak'])[['PF','h1','h2','net']].median().round(2),round(time.time()-t0),'s')

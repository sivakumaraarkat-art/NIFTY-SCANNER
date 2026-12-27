"""10-day plan grid on TRAIN rows only: stop width x target, by stock pool. ret after 0.45% charges+slippage."""
from score import *
STOPS=[1.5,2.5,3.5,99];TGTS=[2.5,4,99]          # in ATRs; 99 = none (stop capped at 20% below entry)
def levels(e,a,s,t):return max(e-s*a,e*.8),(e+t*a if t<99 else e*9)
def grid(j):
    sym,d,b,rows=j;out=[]
    for ix,i,a in rows:
        e=b[i,0];r=[ix]
        for s in STOPS:
            for t in TGTS:
                sl,t1=levels(e,a,s,t);k,px,why=B.exit_trade(d,b,i,e,sl,t1,t1*2);r.append(px/e-1-.0045)
        out.append(r)
    return out
def pools(P):
    rk=lambda f:P.groupby('date')[f].rank(pct=True).fillna(.5);S=score(P,'strength');Z=score(P,'strength+gap+calm');srk=S.groupby(P.date).rank(pct=True);zr=Z.groupby(P.date).rank(pct=True)
    up=P.d200>0;dip=rk('r5')<=.3
    return {'all':P.d200>-9,'old setups':P.setup,'strong 20%':srk>.8,'strong+calm 20%':zr>.8,'uptrend dip':up&dip,'strong dip':(srk>.6)&dip,'uptrend RSI<45':up&(P.rsi<45),'calm uptrend dip':up&dip&(rk('atrp')<.5)}
if __name__=='__main__':
    t0=time.time();P=pd.read_pickle('train.pkl');F=B.load('NSE');P['atr_']=P.atrp*P.entry/(1+P.gap)
    J=[(s,F[s][0],F[s][1],[(ix,i,a) for ix,i,a in zip(g.index,g.i,g.atr_)]) for s,g in P.groupby('sym')]
    with ProcessPoolExecutor(6) as ex:L=[x for r in ex.map(grid,J,chunksize=8) for x in r]
    cols=[f'S{s}/T{t}' for s in STOPS for t in TGTS];G=pd.DataFrame(L,columns=['ix']+cols).set_index('ix').loc[P.index];G.to_pickle('grid_train.pkl')
    h=P.date<'2019-07-01';rows=[]
    for n,m in pools(P).items():
        m=m.astype(bool)
        rows.append([n,int(m.sum())]+[f'{100*G[c][m&h].mean():+.2f}/{100*G[c][m&~h].mean():+.2f}' for c in cols])
    print('avg % per trade, 2017-mid19 / mid19-2021');D=pd.DataFrame(rows,columns=['pool','n']+cols)
    for k in range(0,12,6):print(D[['pool','n']+cols[k:k+6]].to_string(index=False))
    print(round(time.time()-t0),'s')

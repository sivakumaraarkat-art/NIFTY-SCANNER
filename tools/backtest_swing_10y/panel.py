"""Feature panel: top-100 stocks x Mondays. Features use the last completed candle + Monday's open only."""
from ten import *
from trade_selection.profit_target_calculator import calculate_profit_targets as PT
COST=.0045
def feats(j):
    s,d,b,rows,setups=j;o,h,l,c,v=b.T;S=pd.Series;cs=S(c);pc=cs.shift();r=cs.pct_change()
    tr=np.maximum.reduce([h-l,abs(h-pc),abs(l-pc)]);atr=S(tr).rolling(14).mean()
    up=r.clip(lower=0).ewm(alpha=1/14,min_periods=14).mean();dn=(-r.clip(upper=0)).ewm(alpha=1/14,min_periods=14).mean()
    X=pd.DataFrame(dict(r1=r,r5=cs.pct_change(5),r20=cs.pct_change(20),r60=cs.pct_change(60),r120=cs.pct_change(120),
      d20=cs/cs.rolling(20).mean()-1,d50=cs/cs.rolling(50).mean()-1,d200=cs/cs.rolling(200,min_periods=100).mean()-1,
      hi20=cs/S(h).rolling(20).max()-1,hi250=cs/S(h).rolling(250,min_periods=100).max()-1,
      atrp=atr/cs,rsi=100-100/(1+up/dn),vr=S(v)/S(v).rolling(20).mean(),v5=S(v).rolling(5).mean()/S(v).rolling(60).mean(),
      vol60=r.rolling(60).std(),max20=r.rolling(20).max(),turn=np.log((cs*v).rolling(20).mean())))
    X['r120x20']=(1+X.r120)/(1+X.r20)-1;X['smooth']=X.r60/(X.vol60*60**.5)
    hh=S(h).rolling(20).max();out=[]
    for i in rows:
        a=atr[i-1];e=o[i]
        if not a>0 or not e>0:continue
        sl=max(e*.9,min(e-1.5*a,e*.99));t=PT(entry=e,stop_loss=sl,atr=a,high_20d=hh[i-1])
        k,px,why=B.exit_trade(d,b,i,e,sl,t['target1'],t['target2'])
        out.append(dict(sym=s,date=d[i],i=i,entry=e,sl=sl,t1=t['target1'],t2=t['target2'],ret=px/e-1-COST,R=(px-e-COST*e)/(e-sl),why=why,exit=d[k],gap=e/c[i-1]-1,setup=(d[i] in setups),**X.iloc[i-1].to_dict()))
    return out
if __name__=='__main__':
    t0=time.time();F=B.load('NSE');S,uni,M,T=pickle.load(open('sig.pkl','rb'))
    rows={};st={}
    for m,v in S.items():
        for i,c in v:st.setdefault(c['symbol'],set()).add(m)
    for m,u in uni.items():
        for s in u:rows.setdefault(s,[]).append(int(np.searchsorted(F[s][0],m)))
    J=[(s,F[s][0],F[s][1],sorted(r),st.get(s,set())) for s,r in rows.items()]
    with ProcessPoolExecutor(6) as p:L=[x for r in p.map(feats,J,chunksize=8) for x in r]
    P=pd.DataFrame(L).sort_values(['date','sym']).reset_index(drop=True)
    cl=pd.Series({d:T[d][3] for d in sorted(T)});q=pd.DataFrame(dict(n20=cl/cl.rolling(20).mean()-1,n50=cl/cl.rolling(50).mean()-1,n200=cl/cl.rolling(200,min_periods=90).mean()-1,nr20=cl.pct_change(20))).shift(1)
    P=P.merge(q,left_on='date',right_index=True,how='left');P['weak']=P.date.map({pd.Timestamp(m):B.weak(T[m]) for m in M})
    P.to_pickle('panel.pkl');tr=P[P.date<'2021-12-13'];tr.to_pickle('train.pkl')
    print(len(P),'rows, train',len(tr),'setups in train',int(tr.setup.sum()),'nan share',P.isna().mean().round(3)[lambda x:x>0].to_dict(),round(time.time()-t0),'s')

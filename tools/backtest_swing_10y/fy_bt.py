"""Swing plan on Fyers prices with the live functions (live_bt.py). Arg 'nse' = same stocks and code on NSE prices, for a like-for-like check."""
import os
import live_bt as Z
from live_bt import *
def frames(src):
    if src=='fyers':
        out={}
        for p in Path(os.getenv('FY_DIR') or D+'fyers_daily').glob('*.csv'):
            g=pd.read_csv(p);out[p.stem]=(pd.to_datetime(g.date).to_numpy('datetime64[D]'),g[['open','high','low','close','volume']].to_numpy(float),np.ones(len(g),bool))
        return out
    raise SystemExit(src)
def init3(src):
    Z.F=frames(src);val={};mon=np.array(sorted({d for v in Z.F.values() for d in v[0] if d>=np.datetime64('2010-10-01') and pd.Timestamp(d).weekday()==0}))
    for s,(d,b,_) in Z.F.items():
        tv=pd.Series(b[:,3]*b[:,4]).rolling(20).mean().to_numpy()
        for m,i in zip(mon,np.searchsorted(d,mon)):
            if 60<=i<len(d) and d[i]==m and (m-d[i-1]).astype(int)<=6 and b[i-1,3]>=20 and tv[i-1]>=1e7:val.setdefault(m,[]).append((tv[i-1],s,int(i),b[i,0]))
    Z.G={m:pd.DataFrame([x[1:] for x in sorted(v,reverse=True)[:100]],columns=['sym','i','entry']) for m,v in val.items() if len(v)>=100}
def one(m):
    try:return Z.pick(m)
    except RuntimeError as e:print(m,e);return m,[]
def book(src):
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as sec
    init3(src);ms=sorted(Z.G);out=[];op=[]
    with ProcessPoolExecutor(5,initializer=init3,initargs=(src,)) as ex:C=dict(ex.map(one,ms,chunksize=16))
    for m in ms:
        op=[t for t in op if t['exit_date']>=m];n=defaultdict(int);keep=[]
        for c in C[m]:
            s=sec(c['symbol'])
            if s and n[s]>=2:continue
            if s:n[s]+=1
            keep.append(c)
        held={t['symbol'] for t in op};fit,_=fit_to_capital([c for c in keep if c['symbol'] not in held],op,100000)
        for c in fit:
            e,sl=round(c['entry'],2),round(c['stop_loss'],2);xd,px,why=Z.leave(c['symbol'],m,e,sl);t=dict(symbol=c['symbol'],date=m,exit_date=xd,entry_price=e,quantity=c['quantity'],exit=px,why=why);op.append(t);out.append(t)
    return out,len(ms)
if __name__=='__main__':
    t0=time.time();R,n=book('fyers');pickle.dump(R,open('fy_res.pkl','wb'));print(n,'Mondays',round(time.time()-t0),'s');N0=pickle.load(open('live_true.pkl','rb'));print(B.HEAD)
    for k in(.0025,.0045,.0065):print(B.row(f'Fyers cost {k}',cost(R,k)))
    T,U=cost(R,.0045),cost(N0,.0045);q=lambda L_,a,z:[t for t in L_ if a<=str(t['date'])<z]
    for a,z in(('2010','2016-12-20'),('2016-12-20','2022'),('2022','2027')):print(B.row('Fyers '+a,q(T,a,z)));print(B.row('NSE '+a,q(U,a,z)))
    for y in range(2010,2027):print(B.row(f'Fyers {y}',q(T,str(y),str(y+1))))
    A={(t['symbol'],str(t['date'])):t for t in T};Y={(t['symbol'],str(t['date'])):t for t in U};c=A.keys()&Y.keys();print('trades Fyers',len(A),'NSE',len(Y),'same',len(c),'net on same: Fyers',round(sum(A[k]['net'] for k in c)),'NSE',round(sum(Y[k]['net'] for k in c)))
    print('90%',B.ci(T),pd.Series([t['why'] for t in T]).value_counts().to_dict(),'w/o best 10',round(sum(sorted(t['net'] for t in T)[:-10])))
    print('biggest',[(t['symbol'],str(t['date']),round(t['ret'],1)) for t in sorted(T,key=lambda t:-abs(t['ret']))[:12]])

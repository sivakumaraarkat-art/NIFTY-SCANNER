from ten import *
from concurrent.futures import ThreadPoolExecutor
def init():
    global F,S,M,T,sec
    F=B.load('NSE');S,_,M,T=pickle.load(open('sig.pkl','rb'))
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as sec_
    sec=sec_
JOBS=[('live rules',{}),('live + 0.2% slippage',dict(cost=.0045)),('live + 0.4% slippage',dict(cost=.0065)),('no weak-NIFTY rule +0.2%',dict(weak_rule=False,cost=.0045)),('target first if both hit',dict(target_first=True)),('every signal, no money limit +0.2%',dict(limits=False,cost=.0045))]
def one(j):return j[0],B.simulate(F,S,M,T,sec,**j[1])
if __name__=='__main__':
    t0=time.time()
    with ProcessPoolExecutor(3,initializer=init) as p:R=dict(p.map(one,JOBS))
    pickle.dump(R,open('res.pkl','wb'));init()
    print('Mondays',M[0],M[-1],len(M),'weak',sum(B.weak(T[m]) for m in M),'no 09:32 price',sum(T[m][2] is None for m in M));print(B.HEAD)
    for k,v in R.items():print(B.row(k,v))
    b=R['live + 0.2% slippage']
    for y in range(2017,2027):print(B.row(str(y),[x for x in b if str(x['date'])[:4]==str(y)]))
    for a,z in(('2016-12','2021-12-31'),('2022-01-01','2027')):print(B.row(a[:7]+' on',[x for x in b if a<=str(x['date'])<z]))
    for s in sorted({x['setup'] for x in b}):print(B.row(s,[x for x in b if x['setup']==s]))
    print('90% range of avg return',B.ci(b),'live no slip',B.ci(R['live rules']));print('exits',pd.Series([x['why'] for x in b]).value_counts().to_dict(),'scores',pd.Series([x['score'] for x in b]).value_counts().to_dict())
    n=sorted(b,key=lambda x:-x['net']);print('best',[(x['symbol'],str(x['date']),round(x['net']),round(x['ret'],1)) for x in n[:6]]);print('worst',[(x['symbol'],str(x['date']),round(x['net']),round(x['ret'],1),x['why']) for x in n[-8:]]);print('net without best 5',round(sum(x['net'] for x in n[5:])))
    d=[x for x in sorted(T) if x>=M[0]];print('NIFTY %+.0f%%'%(100*(T[d[-1]][3]/T[d[0]][1]-1)),round(time.time()-t0),'s')

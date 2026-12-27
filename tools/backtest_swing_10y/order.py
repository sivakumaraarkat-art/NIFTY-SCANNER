from ten import *
import random
def init():
    global F,S,M,T,sec,TV
    F=B.load('NSE');S,_,M,T=pickle.load(open('sig.pkl','rb'))
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as s_
    sec=s_;TV={}
    for m,v in S.items():
        for i,c in v:
            b=F[c['symbol']][1];TV[m,c['symbol']]=(b[i-20:i,3]*b[i-20:i,4]).mean()
def job(seed):
    if seed=='turnover':s={m:sorted(v,key=lambda x:-TV[m,x[1]['symbol']]) for m,v in S.items()}
    else:
        r=random.Random(seed);s={m:r.sample(sorted(v,key=lambda x:x[1]['symbol']),len(v)) for m,v in S.items()}
    out=[]
    for cost in((.0025,.0045) if seed=='turnover' else (.0045,)):
        t=B.simulate(F,s,M,T,sec,cost=cost);out.append(t)
    if seed=='turnover':return seed,out
    x=B.stats(out[0]);h=B.stats([z for z in out[0] if str(z['date'])>='2022']);return seed,(x['net'],x['pf'],x['dd'],h['net'])
if __name__=='__main__':
    t0=time.time()
    with ProcessPoolExecutor(6,initializer=init) as p:R=dict(p.map(job,['turnover',*range(200)],chunksize=3))
    a,b=R.pop('turnover');pickle.dump((a,b),open('turn.pkl','wb'));print(B.HEAD);print(B.row('live order',a));print(B.row('live order +0.2%',b))
    for y in range(2017,2027):print(B.row(str(y),[x for x in b if str(x['date'])[:4]==str(y)]))
    for n,f in(('to 2021',lambda d:d<'2022'),('2022 on',lambda d:d>='2022')):print(B.row(n,[x for x in b if f(str(x['date']))]))
    print('90% range',B.ci(b),pd.Series([x['why'] for x in b]).value_counts().to_dict(),'net w/o best 5',round(sum(sorted(x['net'] for x in b)[:-5])))
    q=np.array(list(R.values()));print('200 random orders: net 5/50/95%',np.percentile(q[:,0],[5,50,95]).round(),'PF',np.percentile(q[:,1],[5,50,95]).round(2),'positive',(q[:,0]>0).mean(),'worst fall median',np.median(q[:,2]).round(),'2022on 5/50/95',np.percentile(q[:,3],[5,50,95]).round(),round(time.time()-t0),'s')

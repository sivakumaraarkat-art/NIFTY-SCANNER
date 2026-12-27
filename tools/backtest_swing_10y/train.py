from score import *
if __name__=='__main__':
    t0=time.time();J=[(k,p,w,0,.0045) for p in POOLS for w in WEAK for k in KINDS]+[('random',p,w,i,.0045) for p in POOLS for w in WEAK for i in range(30)]
    with ProcessPoolExecutor(6,initializer=init,initargs=('train.pkl',)) as ex:R=list(ex.map(run,J,chunksize=3))
    rows=[]
    for j,t in R:
        a,b,c=(B.stats([x for x in t if f(str(x['date']))]) for f in (lambda d:1,lambda d:d<'2019-07',lambda d:d>='2019-07'))
        rows.append((j[1],'skip weak' if j[2] else 'any day',j[0],a['n'],a['win'],a['pf'],b['pf'],c['pf'],min(b['pf'],c['pf']),a['net'],a['dd']))
    D=pd.DataFrame(rows,columns=['pool','days','score','n','win','PF','PF_h1','PF_h2','worst','net','fall']);D.to_pickle('train_res.pkl')
    N=D[D.score!='random'].sort_values('worst',ascending=False);print(N.round(2).to_string(index=False))
    print(D[D.score=='random'].groupby(['pool','days'])[['PF','PF_h1','PF_h2','net']].median().round(2));print(round(time.time()-t0),'s')

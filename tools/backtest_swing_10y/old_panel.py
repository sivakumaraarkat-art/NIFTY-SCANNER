from old_build import *
import panel as PN
if __name__=='__main__':
    t0=time.time();F=B.load('NSE');cal=sorted({d for v in F.values() for d in v[0]});mon=np.array([d for d in cal if pd.Timestamp(d).weekday()==0 and np.datetime64('2010-10-01')<=d<=np.datetime64('2016-12-12')])
    val={}
    for s,(d,b,eq) in F.items():
        tv=pd.Series(b[:,3]*b[:,4]).rolling(20).mean().to_numpy()
        for m,i in zip(mon,np.searchsorted(d,mon)):
            if 60<=i<len(d) and d[i]==m and eq[i] and (m-d[i-1]).astype(int)<=6 and b[i-1,3]>=20 and tv[i-1]>=1e7:val.setdefault(m,[]).append((tv[i-1],s,int(i)))
    rows={}
    for m,x in val.items():
        for _,s,i in sorted(x,reverse=True)[:100]:rows.setdefault(s,[]).append(i)
    J=[(s,F[s][0],F[s][1],sorted(r),set()) for s,r in rows.items()]
    with ProcessPoolExecutor(6) as p:L=[x for r in p.map(PN.feats,J,chunksize=8) for x in r]
    P=pd.DataFrame(L).sort_values(['date','sym']).reset_index(drop=True);P['weak']=False;P.to_pickle('old.pkl')
    big=[(s,str(d[i])) for s,r in rows.items() for d,b in [F[s][:2]] for i in range(max(1,min(r)),min(len(d),max(r)+15)) if not .7<b[i,0]/b[i-1,3]<1.4]
    print(len(P),'rows',P.date.nunique(),'Mondays',P.date.min(),P.date.max(),'stocks/Monday',P.groupby('date').size().describe()[['min','mean']].to_dict(),'\nbig gaps',len(big),big[:60],round(time.time()-t0),'s')

"""Fyers prices for everything; the 100 most-traded list uses NSE's true turnover, because Fyers does not split-adjust old volumes."""
import fy_bt as Q
from fy_bt import *
_f=Q.frames
def init4(src):
    Z.F=_f('fyers');val={}
    for f,a,z in(('nse_eod_2010','2010-10-01','2016-12-20'),('nse_eod_10y','2016-12-20','2027')):
        B.DATA=Path(D+f);X={s:v for s,v in B.load('NSE').items() if s in Z.F};mon=np.array(sorted({d for v in X.values() for d in v[0] if np.datetime64(a)<=d<np.datetime64(z if len(z)>4 else '2027-01-01') and pd.Timestamp(d).weekday()==0}))
        for s,(d,b,eq) in X.items():
            tv=pd.Series(b[:,3]*b[:,4]).rolling(20).mean().to_numpy();y=Z.F[s][0]
            for m,i in zip(mon,np.searchsorted(d,mon)):
                if 60<=i<len(d) and d[i]==m and eq[i] and (m-d[i-1]).astype(int)<=6 and b[i-1,3]>=20 and tv[i-1]>=1e7:
                    k=int(np.searchsorted(y,m))
                    if 60<=k<len(y) and y[k]==m:val.setdefault(m,[]).append((tv[i-1],s,k,Z.F[s][1][k,0]))
    Z.G={m:pd.DataFrame([x[1:] for x in sorted(v,reverse=True)[:100]],columns=['sym','i','entry']) for m,v in val.items() if len(v)>=90}
Q.init3=init4
if __name__=='__main__':
    print('check, 2010-16 volumes Fyers / NSE (as traded):');B.DATA=Path(D+'nse_eod_2010');X=B.load('NSE');Y=_f('fyers')
    for s,w in(('YESBANK','5:1 split 2017'),('JSWSTEEL','10:1 split 2017'),('GRASIM','5:1 split 2016'),('RELIANCE','bonus 2017, 2024'),('TCS','bonus 2018'),('HINDUNILVR','no split')):
        a=pd.Series(X[s][1][:,4],X[s][0]);p=pd.Series(X[s][1][:,3],X[s][0]);b=pd.Series(Y[s][1][:,4],Y[s][0]);c=pd.Series(Y[s][1][:,3],Y[s][0]);w_=slice('2014-01-01','2014-12-31');print(f'  {s:10} {w:18} volume x{(b/a)[w_].median():.2f}  price x{(c/p)[w_].median():.3f}')
    r,n=Q.book('fyers');pickle.dump(r,open('fy_res_fixed.pkl','wb'));T=cost(r,.0045);q=lambda a,z:[t for t in T if a<=str(t['date'])<z];print(n,'Mondays');print(B.HEAD)
    for k in(.0025,.0045,.0065):print(B.row(f'ALL cost {k}',cost(r,k)))
    for a,z in(('2010','2016-12-20'),('2016-12-20','2022'),('2022','2027')):print(B.row('Fyers '+a,q(a,z)))
    for y in range(2010,2027):print(B.row(str(y),q(str(y),str(y+1))))
    print('90%',B.ci(T),pd.Series([t['why'] for t in T]).value_counts().to_dict(),'w/o best 10',round(sum(sorted(t['net'] for t in T)[:-10])))
    U=pickle.load(open('lfl_old.pkl','rb'))+pickle.load(open('lfl_new.pkl','rb'));a={(t['symbol'],str(t['date'])) for t in T};b={(t['symbol'],str(t['date'])) for t in U};print('NSE same stocks',B.row('',U),'trades same',len(a&b),'of',len(a),len(b))

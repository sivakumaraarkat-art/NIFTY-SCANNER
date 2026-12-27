"""Which stock-years are needed: stocks in NSE's own top 140 by 20-day turnover on any Monday, 400 days before to 30 days after."""
from ten import *
import json
need={}
for f,a,z in(('nse_eod_2010','2010-10-01','2016-12-19'),('nse_eod_10y','2016-12-20','2026-12-24')):
    B.DATA=Path('D:/NiftyScanner/backtest_data_local/'+f);F=B.load('NSE');mon=np.array(sorted({d for v in F.values() for d in v[0] if np.datetime64(a)<=d<=np.datetime64(z) and pd.Timestamp(d).weekday()==0}));V={}
    for s,(d,b,eq) in F.items():
        tv=pd.Series(b[:,3]*b[:,4]).rolling(20).mean().to_numpy()
        for m,i in zip(mon,np.searchsorted(d,mon)):
            if 60<=i<len(d) and d[i]==m and eq[i] and b[i-1,3]>=20 and tv[i-1]>=1e7:V.setdefault(m,[]).append((tv[i-1],s))
    for m,x in V.items():
        for _,s in sorted(x,reverse=True)[:140]:
            t=pd.Timestamp(m)
            for y in range((t-pd.Timedelta(days=400)).year,min((t+pd.Timedelta(days=30)).year,2026)+1):need.setdefault(s,set()).add(y)
need={s:sorted(y) for s,y in need.items()};json.dump(need,open('fy_need.json','w'));print(len(need),'stocks',sum(map(len,need.values())),'stock-years')

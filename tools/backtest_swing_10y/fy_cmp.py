from live_bt import *
Y={p.stem:pd.read_csv(p) for p in Path(D+'fyers_daily').glob('*.csv')}
for f,a,z in(('nse_eod_2010','2010-06-01','2016-12-19'),('nse_eod_10y','2016-12-20','2026-12-24')):
    B.DATA=Path(D+f);F=B.load('NSE');mis=tot=0;rd=[];ve=[];sc=[]
    for s,g in Y.items():
        if s not in F:continue
        d,b,_=F[s];n=pd.DataFrame(b,columns=list('ohlcv'),index=pd.to_datetime(d));y=g.set_index(pd.to_datetime(g.date));yrs=set(y.index.year);n=n[(n.index>=a)&(n.index<=z)&n.index.year.isin(yrs)]
        if len(n)<30:continue
        j=n.join(y[['open','high','low','close','volume']],how='left');tot+=len(j);mis+=j.close.isna().sum();j=j.dropna();rn=j.c.pct_change();ry=j.close.pct_change();x=(rn-ry).abs();rd.append((s,(x>.02).sum(),len(j)));ve.append((j.volume/j.v).median());bad=j.index[x>.05];sc+=[(s,str(t.date()),round(100*rn[t],1),round(100*ry[t],1)) for t in bad]
    k=sum(r[1] for r in rd);print(f,'stock-days',tot,'missing in Fyers',mis,f'{100*mis/tot:.2f}%','days where daily move differs >2%:',k,f'{100*k/tot:.3f}%','>5%:',len(sc),'volume ratio median',np.median(ve).round(3));print('  examples',sc[::max(1,len(sc)//18)][:18])

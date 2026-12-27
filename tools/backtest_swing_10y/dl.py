import sys,io,json,os,time,zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date,timedelta
from pathlib import Path
import pandas as pd,requests
T=Path('D:/NiftyScanner/STOCK_SWING_V1_updated/tools/backtest_nse_swing');sys.path.insert(0,str(T))
import download_refs as R
OLD=Path('D:/NiftyScanner/backtest_data_local/nse_eod');OUT=Path('D:/NiftyScanner/backtest_data_local/nse_eod_10y')
B='https://nsearchives.nseindia.com/';S=requests.Session();S.headers['User-Agent']='Mozilla/5.0'
for k in('stocks','indices'):
    (OUT/k).mkdir(parents=True,exist_ok=True)
    for f in (OLD/k).glob('*.csv'):
        if not (OUT/k/f.name).exists():os.link(f,OUT/k/f.name)
def get(u):
    for a in range(4):
        try:
            r=S.get(B+u,timeout=25)
            if r.status_code==200 and b'<html' not in r.content[:500].lower():return r.content
            if r.status_code==404:return None
        except requests.RequestException:pass
        time.sleep(2*(a+1))
    return 'FAIL'
def day(d):
    bad=[]
    f=OUT/'indices'/f'{d}.csv'
    if not f.exists():
        c=get(f'content/indices/ind_close_all_{d:%d%m%Y}.csv')
        if c=='FAIL':bad.append(f'{d} idx')
        elif c:f.write_bytes(c)
    f=OUT/'stocks'/f'{d}.csv'
    if not f.exists():
        m=f'{d:%b}'.upper();c=get(f'content/historical/EQUITIES/{d:%Y}/{m}/cm{d:%d}{m}{d:%Y}bhav.csv.zip')
        if c=='FAIL':bad.append(f'{d} stk')
        elif c:
            z=zipfile.ZipFile(io.BytesIO(c));x=pd.read_csv(z.open(z.namelist()[0]))
            x['DATE1']=pd.to_datetime(x['TIMESTAMP'],dayfirst=True).dt.strftime('%d-%b-%Y');x['TURNOVER_LACS']=x.TOTTRDVAL/1e5
            x.rename(columns={'OPEN':'OPEN_PRICE','HIGH':'HIGH_PRICE','LOW':'LOW_PRICE','CLOSE':'CLOSE_PRICE','TOTTRDQTY':'TTL_TRD_QNTY'}).to_csv(f,index=False)
    return bad
d,e=date(2016,7,1),date(2021,12,23);D=[]
while d<=e:D.append(d);d+=timedelta(1)          # special weekend sessions too
t=time.time()
with ThreadPoolExecutor(4) as ex:bad=[x for r in ex.map(day,D) for x in r]
print('days stocks',len(list((OUT/'stocks').glob('*'))),'indices',len(list((OUT/'indices').glob('*'))),'failed',bad,round(time.time()-t),'s')
R.OUT=OUT;R.START=date(2016,7,1);R.END=date(2021,11,30)
R.main()
new=json.loads((OUT/'corporate_actions.json').read_text());old=json.loads((OLD/'corporate_actions.json').read_text())
(OUT/'corporate_actions.json').write_text(json.dumps(new+old));print('actions',len(new),'+',len(old))

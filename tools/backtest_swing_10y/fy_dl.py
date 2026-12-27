"""Daily candles from Fyers, one file per stock. Reads prices only. Safe to stop and rerun."""
import json,sys,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.path.insert(0,'D:/NiftyScanner/shared/fyers')
from fyers_sensex import call,ApiError
from fyers_login import client
import pandas as pd
OUT=Path('D:/NiftyScanner/backtest_data_local/fyers_daily');OUT.mkdir(exist_ok=True)
need=json.load(open(Path(__file__).with_name('fy_need.json')));fy=client()
def one(s):
    f=OUT/f'{s}.csv'
    if f.exists():return s,'have'
    for ser in('EQ','BE'):
        rows=[];bad=None
        for y in need[s]:
            try:r=call(fy.history,{'symbol':f'NSE:{s}-{ser}','resolution':'1D','date_format':'1','range_from':f'{y}-01-01','range_to':f'{y}-12-31' if y<2026 else '2026-12-24','cont_flag':'1'})
            except ApiError as e:bad=str(e)[:80];break
            if not isinstance(r,dict) or r.get('s') not in('ok','no_data'):bad=str((r or {}).get('message') if isinstance(r,dict) else r)[:80];break
            rows+=r.get('candles') or []
        if rows and not bad:
            d=pd.DataFrame(rows,columns=['t','open','high','low','close','volume']);d['date']=pd.to_datetime(d.t,unit='s').dt.strftime('%Y-%m-%d')
            d.drop_duplicates('date').sort_values('date').drop(columns='t').to_csv(f,index=False);return s,'ok'
    return s,'FAIL '+(bad or 'no data')
t=time.time();S=sorted(need)
if len(sys.argv)>1:S=S[:int(sys.argv[1])]
with ThreadPoolExecutor(6) as ex:R=dict(ex.map(one,S))
json.dump(R,open(OUT/'_status.json','w'),indent=0);c={}
for v in R.values():c[v[:40]]=c.get(v[:40],0)+1
print(c,round(time.time()-t),'s')

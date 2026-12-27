"""10-year replay of the live swing scan. Reuses tools/backtest_nse_swing; NSE data incl. delisted stocks."""
import sys,re,contextlib,io,pickle,time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
P=Path('D:/NiftyScanner/STOCK_SWING_V1_updated');sys.path.insert(0,str(P/'tools/backtest_nse_swing'));sys.path.insert(0,str(P))
import numpy as np,pandas as pd,csv,gzip
import build_nse as N,backtest as B
O=Path('D:/NiftyScanner/backtest_data_local/nse_eod_10y');N.OUT=O;B.DATA=O
def renames():
    out=[]
    for ln in (O/'symbolchange.csv').read_bytes().decode('latin-1').splitlines()[1:]:
        p=[x.strip() for x in ln.rsplit(',',3)];d=pd.to_datetime(p[-1],format='%d-%b-%Y',errors='coerce') if len(p)==4 else pd.NaT
        if pd.notna(d) and d>=pd.Timestamp('2016-07-01'):out.append((d,p[1],p[2]))
    return sorted(out)
N.renames=renames;f0=N.factor
def factor(s):
    f=f0(s)
    if f==1.0 and re.search(r'spl|sub-?div|consolid|fv ',s,re.I):          # older wording: "FV Split Rs.10 To Rs.2"
        m=re.search(r'r[se]\.?\s*([\d.]+)\D+?r[se]\.?\s*([\d.]+)',s,re.I)
        if m:f=float(m[2].strip('.'))/float(m[1].strip('.'))
    return f
N.factor=factor
def nifty_table():
    idx={}
    for p in sorted((O/'indices').glob('*.csv')):
        with open(p,encoding='latin-1') as f:
            for r in csv.reader(f):
                if r and r[0].strip().lower()=='nifty 50':idx[np.datetime64(p.stem)]=(float(r[2]),float(r[5]))
    at={}
    for p in B.MINUTES.glob('256265_*.csv.gz'):
        for ln in gzip.open(p,'rt'):
            if ln[11:16]=='09:32':at[np.datetime64(ln[:10])]=float(ln.split(',')[1])
    days=sorted(idx);return {d:(idx[a][1],idx[d][0],at.get(d),idx[d][1]) for a,d in zip(days,days[1:])}
B.nifty_table=nifty_table

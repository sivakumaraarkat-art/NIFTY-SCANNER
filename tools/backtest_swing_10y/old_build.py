from ten import *
import csv
O2=Path('D:/NiftyScanner/backtest_data_local/nse_eod_2010');N.OUT=O2;B.DATA=O2
def ren():
    out=[]
    for ln in (Path('D:/NiftyScanner/backtest_data_local/nse_eod_10y')/'symbolchange.csv').read_bytes().decode('latin-1').splitlines()[1:]:
        p=[x.strip() for x in ln.rsplit(',',3)];d=pd.to_datetime(p[-1],format='%d-%b-%Y',errors='coerce') if len(p)==4 else pd.NaT
        if pd.notna(d) and d>=pd.Timestamp('2010-01-01'):out.append((d,p[1],p[2]))
    return sorted(out)
N.renames=ren
if __name__=='__main__':
    t0=time.time();N.main();print('built',round(time.time()-t0),'s')

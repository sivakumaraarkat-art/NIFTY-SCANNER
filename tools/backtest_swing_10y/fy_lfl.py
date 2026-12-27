import fy_bt as Q
from fy_bt import *
seg=sys.argv[1] if len(sys.argv)>1 else None
SEG={'old':('nse_eod_2010','2010-10-01','2016-12-20'),'new':('nse_eod_10y','2016-12-20','2027')}
def frames(src):
    B.DATA=Path(D+SEG[src][0]);F=B.load('NSE');ok={p.stem for p in Path(D+'fyers_daily').glob('*.csv')}
    return {s:v for s,v in F.items() if s in ok}
Q.frames=frames
if __name__=='__main__':
    r,n=Q.book(seg);a,z=SEG[seg][1:];T=[t for t in cost(r,.0045) if a<=str(t['date'])<z];pickle.dump(T,open(f'lfl_{seg}.pkl','wb'));print(B.row(f'NSE prices, Fyers stocks {seg}',T))
    if seg=='new':print(B.row(' 2016-21',[t for t in T if str(t['date'])<'2022']));print(B.row(' 2022-26',[t for t in T if str(t['date'])>='2022']))

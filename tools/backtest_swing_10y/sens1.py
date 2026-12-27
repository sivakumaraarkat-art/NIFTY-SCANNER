"""Cache, per Monday, the 40 best stocks with exact score, size and exit. Source: fyers | old | new (NSE prices, Fyers stocks)."""
import fy_bt as Q
from fy_bt import *
src=sys.argv[1]
if src!='fyers':
    sys.argv=[sys.argv[0],src];import fy_lfl
def work(m):
    L.TOP=40;data,q={},{}
    for r in Z.G[m].itertuples():
        d,b,_=Z.F[r.sym];lo=np.searchsorted(d,m-np.timedelta64(400,'D'));data[r.sym]=pd.DataFrame(b[lo:r.i+1],columns=['open','high','low','close','volume']).assign(date=d[lo:r.i+1]);q[r.sym]=dict(open=r.entry,ltp=r.entry)
    try:
        with contextlib.redirect_stdout(io.StringIO()):c=L.select(data,q,pd.Timestamp(m).date())
    except RuntimeError:return m,[]
    out=[]
    for x in c:
        e,sl=round(x['entry'],2),round(x['stop_loss'],2);n=min(int(1000//abs(x['entry']-x['stop_loss'])),int(35000//x['entry']))
        if n>0:xd,px,why=Z.leave(x['symbol'],m,e,sl);out.append((x['symbol'],x['score']-90,e,n,xd,px))
    return m,out
if __name__=='__main__':
    Q.init3(src);ms=sorted(Z.G);a,z=('2010','2016-12-20') if src=='old' else ('2016-12-20','2027') if src=='new' else ('2010','2027');ms=[m for m in ms if a<=str(m)<z]
    with ProcessPoolExecutor(2,initializer=Q.init3,initargs=(src,)) as ex:pickle.dump(dict(ex.map(work,ms,chunksize=16)),open(f'sens_{src}.pkl','wb'))
    print(src,'ok')

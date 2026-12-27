"""One test of the frozen 10-day plan. FROZEN from plan2.py (2016-21): score strength+gap+calm, 1.5 ATR stop, no target, any Monday, best 3."""
import plan2 as Q2
from score import *
import score as SC
K='strength+gap+calm';W=(K,1.5,False,False,3)
def init2(which):
    if which=='old':
        import old_build
        SC.P=pd.read_pickle('old.pkl');SC.F=B.load('NSE');SC.M=np.array(sorted(set(SC.P.date.values.astype('datetime64[D]'))));SC.T={}
        with contextlib.redirect_stdout(io.StringIO()):
            from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as z
        SC.sec=z
    else:SC.init('hold.pkl')
if __name__=='__main__':
    which=sys.argv[1];t0=time.time()
    fam=[(K,s,False,False,n,0,.0045) for s in(1.5,2.5,3.5) for n in(3,10)];J=fam+[(*W,0,.0025),(*W,0,.0065),(K,1.5,True,False,3,0,.0045)]+[('random',1.5,False,False,3,i,.0045) for i in range(200)]
    with ProcessPoolExecutor(5,initializer=init2,initargs=(which,)) as ex:R=dict(ex.map(Q2.runp,J,chunksize=6))
    pickle.dump({j:R[j] for j in J if j[0]!='random'},open(f'final_{which}.pkl','wb'));b=R[(*W,0,.0045)];print('#####',which);print(B.HEAD);print(B.row('**FROZEN, 0.2% slip**',b));print(B.row('frozen, no slip',R[(*W,0,.0025)]));print(B.row('frozen, 0.4% slip',R[(*W,0,.0065)]));print(B.row('same but old target',R[(K,1.5,True,False,3,0,.0045)]))
    for j in fam[1:]:print(B.row(f'(other) stop {j[1]} top {j[4]}',R[j]))
    for y in sorted({str(x['date'])[:4] for x in b}):print(B.row(y,[x for x in b if str(x['date'])[:4]==y]))
    q=np.array([(s['net'],s['pf']) for s in (B.stats(R[j]) for j in J if j[0]=='random')]);print('random net 5/50/95',np.percentile(q[:,0],[5,50,95]).round(),'PF',np.percentile(q[:,1],[5,50,95]).round(2),'beaten',(q[:,0]<sum(x['net'] for x in b)).mean())
    print('90% range avg return',B.ci(b),'exits',pd.Series([x['why'] for x in b]).value_counts().to_dict(),'w/o best 5',round(sum(sorted(x['net'] for x in b)[:-5])),'best',[(x['symbol'],str(x['date']),round(x['ret'],1)) for x in sorted(b,key=lambda x:-x['net'])[:5]],round(time.time()-t0),'s')

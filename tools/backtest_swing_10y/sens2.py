from ten import *
from collections import defaultdict
L=lambda f:pickle.load(open(f,'rb'))
def init():
    global N,Y,sec
    N={**L('sens_old.pkl'),**L('sens_new.pkl')};Y=L('sens_fyers.pkl')
    with contextlib.redirect_stdout(io.StringIO()):
        from src.scanners.run_options_intraday_scan_powerful_sl import get_stock_sector as z
    sec=z
def book(C,noise,seed):
    r=np.random.default_rng(seed);op=[];out=[]
    for m in sorted(C):
        c=C[m];s=np.array([x[1] for x in c])+(r.normal(0,noise,len(c)) if noise else 0);o=np.argsort(-s)[:10];op=[t for t in op if t[4]>=m];n=defaultdict(int);held={t[0] for t in op};used=sum(t[2]*t[3] for t in op)
        for k in o:
            x=c[k];z=sec(x[0])
            if z and n[z]>=2:continue
            if z:n[z]+=1
            if x[0] in held or used+x[2]*x[3]>100000:continue
            used+=x[2]*x[3];op.append(x);out.append((m,x[3]*(x[5]-x[2]-.0045*x[2])))
    return out
def seg(o):
    q=lambda a,z:sum(p for m,p in o if a<=str(m)<z);w=sum(p for _,p in o if p>0);l=-sum(p for _,p in o if p<0)
    return q('2010','2016-12-20'),q('2016-12-20','2022'),q('2022','2027'),q('2010','2027'),w/l
def job(a):src,nz,s=a;return a,seg(book(N if src=='nse' else Y,nz,s))
if __name__=='__main__':
    init();print('NSE exact',np.round(seg(book(N,0,0)),2));print('Fyers exact',np.round(seg(book(Y,0,0)),2))
    dif=[];ov=[]
    for m in N.keys()&Y.keys():
        a={x[0]:x[1] for x in N[m]};b={x[0]:x[1] for x in Y[m]};dif+=[a[k]-b[k] for k in a.keys()&b.keys()];ov.append(len(set(list(a)[:10])&set(list(b)[:10])))
    dif=np.array(dif);print('score difference sd',dif.std().round(4),'median abs',np.median(abs(dif)).round(4),'90% abs',np.percentile(abs(dif),90).round(4),'top-10 overlap',np.mean(ov).round(2))
    gap=[x[i][1]-x[i+1][1] for x in N.values() for i in range(9) if len(x)>10];print('median score gap between neighbours',np.median(gap).round(4))
    J=[(s,nz,k) for s in('nse','fyers') for nz in(.005,.01,.02) for k in range(200)]
    with ProcessPoolExecutor(5,initializer=init) as ex:R=list(ex.map(job,J,chunksize=10))
    for s in('nse','fyers'):
        for nz in(.005,.01,.02):
            q=np.array([v for a,v in R if a[0]==s and a[1]==nz]);print(s,nz,'| 5/50/95% 2010-16',np.percentile(q[:,0],[5,50,95]).round(-2),'2017-21',np.percentile(q[:,1],[5,50,95]).round(-2),'2022-26',np.percentile(q[:,2],[5,50,95]).round(-2),'ALL',np.percentile(q[:,3],[5,50,95]).round(-2),'PF',np.percentile(q[:,4],[5,50,95]).round(2),'profitable',(q[:,3]>0).mean(),'22-26 profitable',(q[:,2]>0).mean())

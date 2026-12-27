from ten import *
L=lambda f:pickle.load(open(f,'rb'))
N={k:v for k,v in {**L('sens_old.pkl')}.items()};Y={k:v for k,v in L('sens_fyers.pkl').items() if str(k)<'2016-12-20'}
print('Mondays NSE',len(N),'Fyers',len(Y),'only NSE',[str(x) for x in sorted(N.keys()-Y.keys())][:12],'only Fyers',[str(x) for x in sorted(Y.keys()-N.keys())][:12],'empty NSE',sum(not v for v in N.values()),'empty Fyers',sum(not v for v in Y.values()))
pnl=lambda x:x[3]*(x[5]-x[2]-.0045*x[2]);ret=lambda x:100*(x[5]/x[2]-1-.0045)
com=sorted(N.keys()&Y.keys());A=[];Bq=[];same=[]
for m in com:
    a={x[0]:x for x in N[m][:10]};b={x[0]:x for x in Y[m][:10]};ay={x[0]:x for x in N[m]};by={x[0]:x for x in Y[m]}
    same+=[(k,m,a[k],b[k]) for k in a.keys()&b.keys()]
    A+=[(k,m,a[k],by.get(k)) for k in a.keys()-b.keys()];Bq+=[(k,m,b[k],ay.get(k)) for k in b.keys()-a.keys()]
print('top10 same',len(same),'avg ret NSE',np.mean([ret(s[2]) for s in same]).round(3),'Fyers',np.mean([ret(s[3]) for s in same]).round(3),'| only NSE',len(A),np.mean([ret(x[2]) for x in A]).round(3),'| only Fyers',len(Bq),np.mean([ret(x[2]) for x in Bq]).round(3))
D_=[(k,str(m),round(ret(x)-ret(y),1),x[2],y[2],x[5],y[5]) for k,m,x,y in same if abs(ret(x)-ret(y))>.5];print('same pick, different result >0.5%:',len(D_),D_[:12]);print('sum diff rupees on same picks',round(sum(pnl(x)-pnl(y) for _,_,x,y in same)))
for nm,q in(('only NSE',A),('only Fyers',Bq)):
    c=pd.DataFrame([(k,pnl(x),y is None,(x[1]-y[1]) if y else np.nan) for k,m,x,y in q],columns=['s','p','absent','ds']);g=c.groupby('s').agg(n=('p','size'),p=('p','sum'),absent=('absent','sum'),ds=('ds','mean'));print(nm,'absent from other top40',int(c.absent.sum()));print(g.sort_values('n',ascending=False).head(12).round(3).to_string())
yr=lambda q:pd.Series({y:round(sum(pnl(x[2]) for x in q if str(x[1])[:4]==y)) for y in map(str,range(2010,2017))}).to_dict()
print('yearly only NSE',yr(A),'only Fyers',yr(Bq))

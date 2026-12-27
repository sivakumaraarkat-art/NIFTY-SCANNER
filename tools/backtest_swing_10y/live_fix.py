from live_bt import *
out=[]
for w in('old','new'):
    init(w);R=pickle.load(open(f'live_{w}.pkl','rb'));import live_bt as Z;F=Z.F
    for t in R:
        if t['why']=='STOP' and t['exit_date']==t['date']:
            d,b,_=F[t['symbol']];c=b[int(np.searchsorted(d,t['date'])),3];t={**t,'live':t['exit'],'exit':c,'day0':1}
        out.append(t)
g=[t for t in out if t.get('day0')];print('entry-day stops',len(g),'overstated Rs',round(sum(t['quantity']*(t['live']-t['exit']) for t in g)))
pickle.dump(out,open('live_true.pkl','wb'));print(B.HEAD)
for k,n in((.0025,'no slip'),(.0045,'0.2%'),(.0065,'0.4%')):print(B.row('ALL '+n,cost(out,k)))
T=cost(out,.0045);q=lambda a,z:[t for t in T if a<=str(t['date'])<z]
for a,z in(('2010','2016-12-20'),('2016-12-20','2022'),('2022','2027')):print(B.row(a+' to '+z,q(a,z)))
for v in range(2010,2027):print(B.row(str(v),q(str(v),str(v+1))))
print('90%',B.ci(T),'w/o best 10',round(sum(sorted(t['net'] for t in T)[:-10])))
s=[t['net']>0 for t in sorted(T,key=lambda x:(x['exit_date'],x['symbol']))];r=m=0
for x in s:
    r=0 if x else r+1;m=max(m,r)
print('longest losing run',m);W=[t['net'] for t in T if t['net']>0];X=[t['net'] for t in T if t['net']<=0];print('avg win/loss',round(np.mean(W)),round(np.mean(X)))
b=pickle.load(open('final_hold.pkl','rb'))[('strength+gap+calm',1.5,False,False,10,0,.0045)];a=pickle.load(open('final_old.pkl','rb'))[('strength+gap+calm',1.5,False,False,10,0,.0045)];print('research',B.stats(a)['net'],B.stats(b)['net'])

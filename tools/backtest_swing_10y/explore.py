import pandas as pd,numpy as np
P=pd.read_pickle('train.pkl');F=['r1','r5','r20','r60','r120','r120x20','d20','d50','d200','hi20','hi250','atrp','rsi','vr','v5','vol60','max20','turn','smooth','gap']
print('all avg ret %.2f%% R %.3f | setups ret %.2f%% R %.3f'%(100*P.ret.mean(),P.R.mean(),100*P[P.setup].ret.mean(),P[P.setup].R.mean()))
def tab(D,nm):
    print('##',nm,len(D));rows=[]
    for f in F:
        r=D.groupby('date')[f].rank(pct=True);g=pd.cut(r,[0,.2,.4,.6,.8,1],labels=False)
        z=D.R.groupby([D.date,g]).mean().unstack();s=(z[4]-z[0]).dropna()
        h=s.index<'2019-07-01';rows.append((f,*D.R.groupby(g).mean().round(3),s.mean()/s.std()*len(s)**.5,s[h].mean(),s[~h].mean()))
    print(pd.DataFrame(rows,columns=['f','q1','q2','q3','q4','q5','t','spread17-19','spread19-21']).round(3).sort_values('t').to_string(index=False))
tab(P,'top 100');tab(P[P.setup],'existing setups')
for c in('n20','n50','n200','nr20'):print(c,'>0: R %.3f  <=0: R %.3f  n %d/%d'%(P[P[c]>0].R.mean(),P[P[c]<=0].R.mean(),(P[c]>0).sum(),(P[c]<=0).sum()))
print('weak',P.groupby('weak').R.mean().round(3).to_dict())

from score import *
W=('strength+gap+calm','all',False)      # frozen winner of train.py (best weaker-half PF, 2016-21)
if __name__=='__main__':
    t0=time.time();P=pd.read_pickle('panel.pkl');P[P.date>='2022-01-01'].to_pickle('hold.pkl')
    J=[(*W,0,.0045),(*W,0,.0025),(W[0],'all',True,0,.0045)]+[('random','all',w,i,.0045) for w in(False,True) for i in range(200)]
    with ProcessPoolExecutor(6,initializer=init,initargs=('hold.pkl',)) as ex:R=dict(ex.map(run,J,chunksize=8))
    pickle.dump({j:R[j] for j in J[:3]},open('hold_res.pkl','wb'));print(B.HEAD)
    for n,j in zip(('NEW 0.2% slip','NEW no slip','(secondary) same, skip weak days, 0.2%'),J):print(B.row(n,R[j]))
    b=R[J[0]]
    for y in range(2022,2027):print(B.row(str(y),[x for x in b if str(x['date'])[:4]==str(y)]))
    old=[x for x in pickle.load(open('turn.pkl','rb'))[1] if str(x['date'])>='2022'];print(B.row('OLD live rules 0.2%',old))
    print('90% range new',B.ci(b),'exits',pd.Series([x['why'] for x in b]).value_counts().to_dict(),'net w/o best 5',round(sum(sorted(x['net'] for x in b)[:-5])))
    for w,j in((False,J[0]),(True,J[2])):
        q=np.array([(lambda s:(s['net'],s['pf']))(B.stats(R[k])) for k in J[3:] if k[2]==w]);me=B.stats(R[j])
        print('random skip_weak',w,'net 5/50/95',np.percentile(q[:,0],[5,50,95]).round(),'PF',np.percentile(q[:,1],[5,50,95]).round(2),'share of random beaten by new',(q[:,0]<me['net']).mean(),'by PF',(q[:,1]<me['pf']).mean())
    # rank quality without money limits
    H=pd.read_pickle('hold.pkl');s=score(H,W[0]);g=pd.cut(s.groupby(H.date).rank(pct=True),[0,.2,.4,.6,.8,1],labels=False);print('avg return % by score fifth (low to high)',(100*H.ret.groupby(g).mean()).round(2).tolist())
    m=H.ret.groupby([H.date,g]).mean().unstack();z=(m[4]-m[0]).dropna();print('top minus bottom fifth %.2f%%, t %.2f'%(100*z.mean(),z.mean()/z.std()*len(z)**.5))
    T=pickle.load(open('sig.pkl','rb'))[3];d=[x for x in sorted(T) if str(x)>='2022-01-03'];print('NIFTY %+.0f%%'%(100*(T[d[-1]][3]/T[d[0]][1]-1)),round(time.time()-t0),'s')

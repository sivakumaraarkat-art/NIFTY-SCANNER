from ten import *
if __name__=='__main__':
    t=time.time()
    if 'build' in sys.argv:N.main();print('built',round(time.time()-t));sys.exit()
    F=B.load('NSE');T=nifty_table();cal=sorted(T)
    mon=np.array([d for d in cal if pd.Timestamp(d).weekday()==0 and d>=np.datetime64('2016-12-26')])
    with ProcessPoolExecutor(6) as pool:sig,uni=B.scan(F,mon,'live',pool)
    pickle.dump((sig,uni,mon,T),open('sig.pkl','wb'));print('scan',len(mon),'Mondays',sum(map(len,sig.values())),'setups',round(time.time()-t),'s')

import sys,glob,json,os,pickle,statistics as st
sys.path.insert(0,r"D:/NiftyScanner/STOCK_SWING_V1_updated/tools/backtest_hero_zero_1y")
from datetime import datetime
import sim_hz as z
D=pickle.load(open("D:/NiftyScanner/backtest_data_local/results_hero_zero_1y/market.pkl","rb"))[0]["SENSEX"]
rows={}
for f in glob.glob(sys.argv[1]+"/**/sensex_hero_zero_2*.json",recursive=True):
    d=json.load(open(f,encoding="utf-8")); b=os.path.basename(f)[17:32]
    for c in d.get("candidates",[]): rows[b]=(c["option_symbol"],c["strike"],c["option_type"],c["ltp"],c.get("spot_price"),c.get("volume"),d.get("is_fallback"))
# runs known only from the VM listing
for b,s,k,t,l,sp in [("20261210_141554","x",83500,"PE",8.0,83936),("20261210_143023","x",83700,"PE",10.9,84041),("20261210_143700","x",83700,"PE",11.15,83983),("20261210_144944","x",83800,"PE",8.9,84029),("20261210_145510","x",83800,"PE",10.1,83978),("20261217_140011","x",83700,"CE",10.55,83429),("20261217_143020","x",83800,"CE",12.05,83623),("20261217_145717","x",83600,"CE",12.8,83503)]: rows.setdefault(b,(s,k,t,l,sp,1,False))
out=[]
for b,(s,K,t,l,sp,vol,fb) in sorted(rows.items()):
    ts=datetime.strptime(b,"%Y%m%d_%H%M%S"); m=(ts.hour*60+ts.minute)-555
    if fb or vol in (0,250000000) or ts.date() not in D or not 0<m<374: continue
    day=D[ts.date()]
    if abs(day.c[m]-sp)>120 or ts.weekday()!=3: continue
    lo,hi=.02,2.0
    for _ in range(60):
        x=(lo+hi)/2
        if z.opt_price(day.c,m,sp,K,x,t)<l: lo=x
        else: hi=x
    k=x/(day.vix[m]/100); out.append((ts,k)); print(b,t,K,"away",round(abs(K-sp)),"ltp",l,"vix",day.vix[m],"IV multiple",round(k,2))
a=[k for ts,k in out if ts.strftime("%H%M")<"1500"]; one=[k for ts,k in out if "1425"<=ts.strftime("%H%M")<="1440"]
print("n",len(out),"median before 15:00",round(st.median(a),2),"| around 14:30:",[round(x,2) for x in one],"median",round(st.median(one),2) if one else None)

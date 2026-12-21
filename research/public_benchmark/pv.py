import pandas as pd,numpy as np,os,glob
H=os.environ["HOME"]
x=pd.read_pickle(H+"/corpus.pkl.gz"); x["date"]=pd.to_datetime(x["date"])
x=x.drop_duplicates(["date","sym"])
P=lambda c:x.pivot(index="date",columns="sym",values=c).astype("float32")
O,C,V=P("open"),P("close"),P("volume"); del x
n=C.notna().sum(axis=1); keep=n>500; O,C,V=O[keep],C[keep],V[keep]
O=O.where(O>0); C=C.where(C>0); O=O.where(V>0)
Cf=C.ffill(); val=(C*V); av=val.rolling(20,min_periods=15).mean()
hist=C.notna().rolling(252).sum()>=240
elig=(C>=1000)&hist&(V>0)
U=av.where(elig).rank(axis=1,ascending=False)<=200
r=Cf.pct_change(fill_method=None); r=r.clip(-.35,.35 if False else 3)
bad=(r.abs()>.31); print("returns beyond 31% limit (unadjusted/relist):",int((bad&U.shift(1,fill_value=False)).sum().sum()))
r=r.where(~bad,0)
ov=(O/Cf.shift(1)-1); ov=ov.where(ov.abs()<=.31); it=(C/O-1); it=it.where(it.abs()<=.65)
uni=r.where(U.shift(1,fill_value=False)).mean(axis=1).fillna(0); idx=(1+uni).cumprod(); mk=(idx>idx.rolling(200).mean())
def pick(score,k=10):
    s=score.where(U); return (s.rank(axis=1,ascending=False,method="first")<=k)

pr=r.shift(1); UU=U.shift(1,fill_value=False); y=C.index.year
print("prev-day return bucket -> next day open->close (gross) / excess vs universe same day; date-clustered t")
base=it.where(UU).mean(axis=1)
for lo,hi in ((-.31,-.05),(-.05,-.02),(-.02,0),(0,.02),(.02,.05),(.05,.10),(.10,.20),(.20,.31)):
    m=UU&(pr>=lo)&(pr<hi); d=it.where(m).mean(axis=1); o=[]
    for a,b in (("2016","2020"),("2021","2026-06")):
        z=d[a:b].dropna(); e=(d-base)[a:b].dropna(); o.append(f"{z.mean()*100:+.2f}% ex {e.mean()*100:+.2f}% t={e.mean()/e.std()*len(e)**.5:5.1f}")
    yb=(d-base).groupby(y).mean(); print(f"{lo:+.0%}..{hi:+.0%} n/d={m.sum(axis=1).mean():5.1f} | "+" | ".join(o)+f" | yrs excess<0: {(yb.dropna()<0).sum()}/{yb.notna().sum()}")
r5=(Cf/Cf.shift(5)-1).shift(1)
for lo,hi in ((-.6,-.1),(-.1,0),(0,.1),(.1,.2),(.2,.4),(.4,5)):
    m=UU&(r5>=lo)&(r5<hi); d=it.where(m).mean(axis=1); o=[]
    for a,b in (("2016","2020"),("2021","2026-06")):
        e=(d-base)[a:b].dropna(); o.append(f"{d[a:b].mean()*100:+.2f}% ex {e.mean()*100:+.2f}% t={e.mean()/e.std()*len(e)**.5:5.1f}")
    print(f"5d {lo:+.0%}..{hi:+.0%} | "+" | ".join(o))

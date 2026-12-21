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

F=pd.read_pickle(H+"/flow.pkl.gz").reindex(index=C.index,columns=C.columns)
Hh=pd.read_pickle(H+"/corpus.pkl.gz"); Hh["date"]=pd.to_datetime(Hh["date"]); Hh=Hh.drop_duplicates(["date","sym"]).pivot(index="date",columns="sym",values="high").astype("float32").reindex(index=C.index,columns=C.columns)
fw=ov.shift(-1)       # close t -> open t+1
fd=it.shift(-1)       # next open->close
yrs=C.index.year
def ev(name,mask,cost=.0033,k=10,rank=None,ret=None,show=True):
    ret=fw if ret is None else ret
    m=mask&U; sc=(r if rank is None else rank).where(m); p=(sc.rank(axis=1,ascending=False,method="first")<=k)
    q=ret.where(p); cnt=(p&ret.notna()).sum(axis=1); d=(q.fillna(0).sum(axis=1)-cnt*cost)/k
    o=[]
    for a,b in (("2016","2020"),("2021","2026-06")):
        z=d[a:b]; nn=cnt[a:b].sum(); g=q[a:b].stack(); eq=(1+z).cumprod(); o.append(f"{g.mean()*100:+.3f}%gross n/d={nn/len(z):4.1f} net/tr={(g.mean()-cost)*100:+.3f}% t={z.mean()/z.std()*len(z)**.5:5.1f} mdd={(eq/eq.cummax()-1).min()*100:4.0f}%")
    print(f"{name:34s}| "+" | ".join(o)); return d
A=U&True
d0=ev("raw top gainers",A)
print("share of picks at >=29% (limit-up):",float(((r>=.29)&(r.where(U).rank(axis=1,ascending=False)<=10)).sum().sum()/ (r.where(U).rank(axis=1,ascending=False)<=10).sum().sum()))
nl=(r<.28)&~((C>=Hh)&(r>=.25))
ev("excl limit-up",nl)
for hi in (.20,.15,.10): ev(f"gain<{hi:.0%}",r<hi)
for lo,hi in ((.02,.05),(.05,.10),(.10,.15),(.15,.20),(.20,.28),(.28,.31)): ev(f"bucket {lo:.0%}-{hi:.0%}",(r>=lo)&(r<hi),k=200)
ev("bucket down <-5%",r<-.05,k=200); ev("all universe",A,k=200)
cl=(C-0)/(Hh); ev("gain5-20 & close within2% of high",(r>=.05)&(r<.20)&(C>=Hh*.98)); ev("gain5-20 & close >5% below high",(r>=.05)&(r<.20)&(C<Hh*.95))
fi=F/val; ev("gain5-20 & inst+for>5% val",(r>=.05)&(r<.20)&(fi>.05)); ev("gain5-20 & inst+for<-5%",(r>=.05)&(r<.20)&(fi<-.05))
B=(r>=.05)&(r<.20)
for c in (.0023,.0033,.005,.007): ev(f"gain5-20 cost {c:.2%}",B,cost=c)
sf=B&mk.to_frame().values if False else B.where(mk,False).astype(bool); ev("gain5-20 +mkt filter",sf)
U100=av.where(elig).rank(axis=1,ascending=False)<=100; ev("gain5-20 top100 liq",B&U100)
d=ev("gain5-20 (base)",B); print((d.groupby(yrs).sum()*100).round(1).to_dict()); print("worst days",(d.nsmallest(6)*100).round(1).to_dict())
print("same names next day open->close"); ev("  ",B,ret=fd,cost=0)
# intraday of universe by month stats
u=it.where(U.shift(1,fill_value=False)).mean(axis=1); print("universe intraday mean %/day by yr",(u.groupby(yrs).mean()*100).round(2).to_dict()); uo=ov.where(U.shift(1,fill_value=False)).mean(axis=1); print("overnight",(uo.groupby(yrs).mean()*100).round(2).to_dict())

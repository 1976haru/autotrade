
import pandas as pd,glob,os,numpy as np
b=os.environ["HOME"]+"/mnt/autotrade/data/market/"
L=[]
for dn in ("robust_intraday_5m","diversified_5m"):
    for f in glob.glob(b+dn+"/*.csv"):
        d=pd.read_csv(f); t=pd.to_datetime(d["timestamp"].str[:19]); d["d"]=t.dt.date; d["m"]=t.dt.hour*60+t.dt.minute; d["s"]=os.path.basename(f)[:6]; d["src"]=dn; L.append(d[["src","s","d","m","open","close"]])
x=pd.concat(L); print(x.groupby("src").agg(n=("s","nunique"),a=("d","min"),b=("d","max")))
x=x.drop_duplicates(["s","d","m"]); g=x.groupby(["s","d"])
def at(m): return x[x.m<=m].groupby(["s","d"]).close.last()
o=g.open.first(); q=pd.DataFrame({"o":o,"0930":at(570),"0950":at(590),"1030":at(630),"1200":at(720),"1400":at(840),"1510":at(910),"c":g.close.last(),"n":g.size()}); q=q[q.n>=60]
q["pc"]=q.groupby(level=0).c.shift(1); q["ppc"]=q.groupby(level=0).c.shift(2); q["pr"]=q.pc/q.ppc-1; q["gap"]=q.o/q.pc-1
def S(z):
    k=z.groupby(level=1).mean().dropna(); return f"{z.mean()*100:+.3f}% t={k.mean()/k.std()*len(k)**.5:5.1f}"
for a,c in (("o","0930"),("0930","0950"),("0950","1030"),("1030","1200"),("1200","1400"),("1400","1510"),("0950","1510"),("o","c")): print(a,"->",c,S(q[c]/q[a]-1),len(q))
z=q["1510"]/q["0950"]-1; z=z.where(z.abs()<.3).dropna(); 
for lo,hi in ((-.31,-.05),(-.05,0),(0,.02),(.02,.05),(.05,.1),(.1,.31)): m=(q.pr>=lo)&(q.pr<hi); print(f"prev {lo:+.0%}..{hi:+.0%} 0950->1510",S(z[m.reindex(z.index)]),int(m.sum()))
up=q["0950"]/q.pc-1
for lo,hi in ((-.31,-.02),(-.02,0),(0,.02),(.02,.05),(.05,.1),(.1,.31)): m=(up>=lo)&(up<hi); print(f"day chg at 0950 {lo:+.0%}..{hi:+.0%}",S(z[m.reindex(z.index)]),int(m.sum()))

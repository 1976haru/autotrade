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
dates=C.index; per=dates.to_period("M"); mend=np.r_[per[1:]!=per[:-1],False]
wk=dates.to_period("W"); wend=np.r_[wk[1:]!=wk[:-1],False]
COST=.0033
def port(sel,reb,filt):
    """weights set at close t (reb), traded at open t+1; daily returns with open split"""
    W=np.zeros(C.shape,dtype="float32"); cur=np.zeros(C.shape[1],dtype="float32"); S=sel.values; m=mk.values
    R=np.zeros(len(dates)); ovv=np.nan_to_num(ov.values); itv=np.nan_to_num(it.values); rv=np.nan_to_num(r.values); ovok=np.isfinite(ov.values)&np.isfinite(it.values)
    for i in range(1,len(dates)):
        if reb[i-1]:
            new=np.zeros_like(cur); k=np.flatnonzero(S[i-1]&ovok[i])
            if len(k) and (not filt or m[i-1]): new[k]=.1
            R[i]=(cur*ovv[i]).sum()+(new*itv[i]).sum()-np.abs(new-cur).sum()*COST/2
            cur=new
        else: R[i]=(cur*rv[i]).sum()
    return pd.Series(R,dates)
def daily(sel,ret,filt):
    s=sel if ret is it else sel
    q=ret.where(sel.shift(1,fill_value=False)); R=q.fillna(0).where(sel.shift(1,fill_value=False)).sum(axis=1)/10-(sel.shift(1,fill_value=False)&ret.notna()).sum(axis=1)/10*COST
    return R.where(mk.shift(1,fill_value=False),0) if filt else R
fl=glob.glob(H+"/flow.pkl.gz")
sc={}
sc["S1 momentum12-1"]=(Cf.shift(21)/Cf.shift(252)-1,"m"); sc["S2 52w-high"]=(Cf/Cf.rolling(252).max(),"m")
sc["S3 low-vol"]=(-r.rolling(60).std(),"m"); sc["S4 5d-reversal"]=(-(Cf/Cf.shift(5)-1),"w")
out={}
for k,(s,f) in sc.items():
    for z in (0,1): out[k+(" +mkt" if z else "")]=port(pick(s),mend if f=="m" else wend,z)
if fl:
    F=pd.read_pickle(fl[0]).reindex(index=dates,columns=C.columns)
    ev=(val>5*av.shift(1))&(r>0)&U; s5=(F/av).where(ev&(F>0))
    # 4 weekly tranches of 20d hold: approximate with positions of signals in last 20d, 10 best each week-end
    s5w=s5.rolling(5,min_periods=1).max(); sel=pick(s5w)
    for z in (0,1):
        tr=[]
        we=np.flatnonzero(wend)
        for t in range(4):
            reb=np.zeros(len(dates),bool); reb[we[t::4]]=True; tr.append(port(sel,reb,z))
        out["S5 vol5x+inst/for"+(" +mkt" if z else "")]=sum(tr)/4
g=pick(r)
for z in (0,1):
    out["S6 overnight top gainers"+(" +mkt" if z else "")]=daily(g,ov,z); out["S7 intraday same names"+(" +mkt" if z else "")]=daily(g,it,z)
out["-- universe EW (no cost)"]=uni
out["-- universe overnight"]=ov.where(U.shift(1,fill_value=False)).mean(axis=1).fillna(0); out["-- universe intraday"]=it.where(U.shift(1,fill_value=False)).mean(axis=1).fillna(0)
def st(R,a,b):
    R=R[a:b]; e=(R-uni[a:b]); eq=(1+R).cumprod(); y=len(R)/247
    return eq.iloc[-1]**(1/y)-1,(eq/eq.cummax()-1).min(),e.mean()/e.std()*len(e)**.5 if e.std()>0 else 0
print(f"{'':32s}{'IS cagr':>9}{'mdd':>7}{'t_ex':>6} |{'OOS cagr':>9}{'mdd':>7}{'t_ex':>6}")
for k,R in out.items():
    a=st(R,"2016","2020");b=st(R,"2021","2026-06"); print(f"{k:32s}{a[0]*100:8.1f}%{a[1]*100:6.0f}%{a[2]:6.1f} |{b[0]*100:8.1f}%{b[1]*100:6.0f}%{b[2]:6.1f}")
pd.DataFrame(out).to_pickle(H+"/out.pkl")

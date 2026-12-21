import pandas as pd,glob,os
b=os.environ["HOME"]+"/mnt/autotrade/data/market/kr_supply_demand/"; o={}
for f in sorted(glob.glob(b+"[0-9]*.csv")):
    d=pd.read_csv(f)
    if len(d) and "기관합계" in d and "외국인합계" in d: o[os.path.basename(f)[:6]]=pd.Series((d["기관합계"]+d["외국인합계"]).values,pd.to_datetime(d["date"]),dtype="float32").groupby(level=0).last()
pd.DataFrame(o).to_pickle(os.environ["HOME"]+"/flow.pkl.gz")

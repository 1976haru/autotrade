import pandas as pd,glob,os,time
b=os.environ["HOME"]+"/mnt/autotrade/data/market/kr_daily_corpus/"
o=[];t=time.time()
for f in sorted(glob.glob(b+"[0-9]*.csv")):
    d=pd.read_csv(f); d["sym"]=os.path.basename(f)[:6]; o.append(d)
x=pd.concat(o); print(x.shape,x.dtypes,time.time()-t); x.to_pickle(os.environ["HOME"]+"/mnt/outputs/corpus.pkl.xz" if False else os.environ["HOME"]+"/corpus.pkl.gz")

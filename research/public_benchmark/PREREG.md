# Public-strategy benchmark on KR daily corpus - fixed BEFORE any result (2026-12-22)
Data: kr_daily_corpus 2015-01..2026-06 incl. delisted. IS = 2016-2020, OOS = 2021-01..2026-06.
Universe each day: top 200 by trailing 20d mean trading value (close*volume), close>=1000, 252 bars history. Known at close of t.
Signal at close t, fill at OPEN t+1 (S6 overnight: buy close t, sell open t+1). Round trip cost 0.33%. 10 names equal weight.
Missing price after entry (delisting) = last price carried.
S1 momentum 12-1 monthly; S2 52w-high proximity monthly; S3 low 60d vol monthly; S4 5d losers weekly;
S5 volume>5x 20d avg & up day, highest (foreign+inst net buy / 20d value), hold 20d (weekly tranche); S6 overnight top-10 day gainers; S7 same names next day open->close.
Each also with market filter (universe EW index > its 200d mean, else cash).  = 14 tests.
Pass: OOS net CAGR>2% (cash), OOS excess over universe EW: t>2.5 (multiple-test), IS excess>0, MDD not worse than universe EW.

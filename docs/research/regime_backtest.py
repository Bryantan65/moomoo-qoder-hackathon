"""Regime overlay research (2026-11-20). Usage: python regime_backtest.py <dir with SPY.csv QQQ.csv IWM.csv: date,close>.
Daily closes from moomoo history-kline (forward-adjusted). Signals at close t act on the t->t+1 return; 5bp per unit
turnover; inverse-ETF hedge pays a 0.89%/yr expense ratio. Not tuned: the regime rule was fixed before the run."""
import sys, numpy as np, pandas as pd
D = sys.argv[1]
px = pd.concat({s: pd.read_csv(f"{D}/{s}.csv", header=None, index_col=0, parse_dates=True)[1] for s in ("SPY", "QQQ", "IWM")}, axis=1)
px = px[px.index >= "1999-01-01"]
ret = px.pct_change()

def rsi(c, p=2):
    d = c.diff(); up = d.clip(lower=0).ewm(alpha=1/p, adjust=False).mean(); dn = (-d.clip(upper=0)).ewm(alpha=1/p, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))

def dip_held(c, allow):
    r, s200, s5 = rsi(c).values, c.rolling(200).mean().values, c.rolling(5).mean().values
    held, out = False, []
    for i, x in enumerate(c.values):
        if np.isnan(x) or np.isnan(s200[i]): held = False
        elif held:
            if x > s5[i]: held = False
        elif r[i] < 10 and x > s200[i] and allow[i]: held = True
        out.append(1.0 if held else 0.0)
    return pd.Series(out, index=c.index)

s20, s50, s200 = px.rolling(20).mean(), px.rolling(50).mean(), px.rolling(200).mean()
off_i = ((px < s50) & (s20 < s50)).where(s50.notna())
votes = off_i.sum(axis=1); avail = off_i.notna().sum(axis=1)
risk_off = (votes >= np.ceil((avail + 1) / 2)) & (avail > 0)          # majority of the indices that exist
alt_off = ((px["SPY"] < s200["SPY"]))                                   # robustness: SPY below its 200-day

def book(allow_mask, hedge=0.0, mask=risk_off):
    held = pd.concat({s: dip_held(px[s], allow_mask.values) for s in px}, axis=1)
    w = held / 3.0
    h = (-hedge * mask.astype(float))
    gross = (w.shift(1) * ret).sum(axis=1) + h.shift(1) * ret["SPY"]
    turnover = w.diff().abs().sum(axis=1) + h.diff().abs()
    fee = (h.shift(1).abs() * 0.0089 / 252)                             # inverse-ETF expense ratio
    return (gross - turnover * 0.0005 - fee).fillna(0.0), w.sum(axis=1).shift(1)

def stats(r):
    r = r[r.index >= START]; eq = (1 + r).cumprod()
    vol = r.std() * np.sqrt(252); ann = eq.iloc[-1] ** (252 / len(r)) - 1
    return f"ann {ann*100:5.1f}%  vol {vol*100:4.1f}%  sharpe {r.mean()/r.std()*np.sqrt(252):5.2f}  maxDD {((eq/eq.cummax())-1).min()*100:6.1f}%"

def period(r, a, b):
    r = r[(r.index >= a) & (r.index <= b)]
    return f"{((1+r).prod()-1)*100:6.1f}%"

START = "2001-03-01"
always = pd.Series(True, index=px.index)
variants = {
    "DIP as live": book(always)[0],
    "DIP, no entries in risk-off": book(~risk_off)[0],
    "  + 25% SPY hedge in risk-off": book(~risk_off, 0.25)[0],
    "  + 50% SPY hedge in risk-off": book(~risk_off, 0.50)[0],
    "DIP + 25% hedge (no entry filter)": book(always, 0.25)[0],
    "robust: no entries when SPY<200d": book(~alt_off, 0.0, alt_off)[0],
    "robust: + 25% hedge when SPY<200d": book(~alt_off, 0.25, alt_off)[0],
}
spy = ret["SPY"].fillna(0)
variants["SPY buy & hold"] = spy
variants["SPY: cash in risk-off"] = (spy * (~risk_off).astype(float).shift(1)).fillna(0)
variants["SPY: short in risk-off"] = (spy * (1 - 2 * risk_off.astype(float)).shift(1)).fillna(0)
print(f"{START} -> {px.index[-1].date()}  risk-off days {risk_off[risk_off.index>=START].mean()*100:.1f}%  flips {int(risk_off[risk_off.index>=START].astype(int).diff().abs().sum())}")
periods = [("2001-03-01","2002-12-31","dotcom"),("2007-10-01","2009-03-31","2008"),("2020-02-15","2020-04-30","covid"),("2022-01-01","2022-12-31","2022"),("2023-01-01","2026-11-19","2023-26")]
print(f"{'':38s} {'full period':58s} " + " ".join(f"{p[2]:>7s}" for p in periods))
for k, r in variants.items():
    print(f"{k:38s} {stats(r):58s} " + " ".join(f"{period(r,a,b):>7s}" for a,b,_ in periods))
print("regime now:", "RISK-OFF" if risk_off.iloc[-1] else "normal", dict(off_i.iloc[-1]))

def dip_held_exit(c, allow):
    r, s200, s5 = rsi(c).values, c.rolling(200).mean().values, c.rolling(5).mean().values
    held, out = False, []
    for i, x in enumerate(c.values):
        if np.isnan(x) or np.isnan(s200[i]) or not allow[i]: held = False
        elif held:
            if x > s5[i]: held = False
        elif r[i] < 10 and x > s200[i]: held = True
        out.append(1.0 if held else 0.0)
    return pd.Series(out, index=c.index)
held = pd.concat({s: dip_held_exit(px[s], (~risk_off).values) for s in px}, axis=1); w = held / 3.0
r_exit = ((w.shift(1) * ret).sum(axis=1) - w.diff().abs().sum(axis=1) * 0.0005).fillna(0)
print(f"{'DIP, sell holdings in risk-off':38s} {stats(r_exit):58s} " + " ".join(f"{period(r_exit,a,b):>7s}" for a,b,_ in periods))
# split-half robustness of the entry filter
for a, b in (("2001-03-01", "2013-12-31"), ("2014-01-01", "2026-11-19")):
    START = a
    for k in ("DIP as live", "DIP, no entries in risk-off"):
        r = variants[k]; r = r[r.index <= b]
        print(f"  {a[:4]}-{b[:4]} {k:32s} {stats(r)}")

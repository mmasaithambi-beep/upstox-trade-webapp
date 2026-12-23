"""Replay the live rules over past real candles: python3 tools/replay.py

A sanity check, not a full backtest: past option chains and order books are unavailable, so those
categories score 0; India VIX and turnover are assumed acceptable; ETF volume stands in for futures volume;
exits are checked on 15m bars. LINK history is limited to one month.
"""
import os,sys,bisect,tempfile
sys.path.insert(0,os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import timedelta
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from paper_trader import config as C,feeds,signals
from paper_trader.broker import Account
import urllib.parse
def hist(k,u,n,chunk,total):
    out={};e=feeds.day()
    for i in range(total//chunk):
        a=e-timedelta(days=chunk)
        for b in feeds._bars(feeds._get(f"{feeds.UPSTOX}/v3/historical-candle/{urllib.parse.quote(k,safe='')}/{u}/{n}/{e}/{a}")['data']['candles']): out[b['t']]=b
        e=a
    return sorted(out.values(),key=lambda b:b['t'])
def go(name):
    a=C.ASSETS[name]
    if name=='LINK':
        d,h,m=feeds.yahoo('LINK-INR','1d','2y'),feeds.yahoo('LINK-INR','1h','3mo'),feeds.yahoo('LINK-INR','15m','1mo');tr=m;V=None
    else:
        d=hist(a['index'],'days',1,700,700);h=hist(a['index'],'hours',1,60,240);m=hist(a['index'],'minutes',15,28,168);tr=hist(a['trade'],'minutes',15,28,168);V=tr
        rg=lambda b:(b['t']+19800)%86400<55800; h=[b for b in h if rg(b)];m=[b for b in m if rg(b)]
    td=[feeds.day(b['t']) for b in d];th=[b['t'] for b in h];tt=[b['t'] for b in tr]
    acc=Account(tempfile.mkdtemp());acc.log=lambda *x,**k:None
    sc=Counter();mx=0;n=0;block=Counter();hi=0
    for i in range(80,len(m)):
        now=m[i]['t']+900
        j=bisect.bisect_right(th,now-3600);k=bisect.bisect_left(td,feeds.day(m[i]['t']))
        if j<130 or k<130: continue
        q=bisect.bisect_right(tt,m[i]['t'])
        if acc.s['position']: acc.manage(a,tr[max(0,q-1):q],now)
        vol=d[max(0,k-25):k] if V is None else V[max(0,q-300):q]
        f=dict(d=d[k-250 if k>250 else 0:k],h1=h[j-130:j],m15=m[i-79:i+1],m1=[dict(tr[q-1],t=now-30)],open=True,close=(now+19800)//86400*86400-19800+55800 if a['exch'] else None,vol=vol,vol_kind='daily' if V is None else 'x',turnover=1e9,chain=None)
        v,p=signals.score(f);t,g=signals.gates(a,f,v,p,15,now);n+=1;sc[t//10*10]+=1;mx=max(mx,t)
        if t>70: hi+=1; block.update(g)
        acc.roll(now)
        if not g:
            r=acc.enter(name,a,tr[q-1]['c'],signals.stop_pct(v),t,p,now)
            if r: block[r[:40]]+=1
        acc.mark(now)
    s=acc.stats();return name,n,'max',mx,'bars>70',hi,dict(sorted(sc.items())),dict(block),{k:s[k] for k in('trades','wins','total_return','max_drawdown','profit_factor')},[(x['reason'],round(x['pnl'])) for x in acc.s['trades']]
if __name__=='__main__':
    with ProcessPoolExecutor(4) as ex:
        for r in ex.map(go,C.ASSETS): print(*r,'\n')

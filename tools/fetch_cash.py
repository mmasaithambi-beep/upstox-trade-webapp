"""Download NSE end-of-day share prices, including companies later delisted: python3 tools/fetch_cash.py OUT_FOLDER [start_year]
One gzip CSV per day, EQ/BE series: symbol,isin,open,high,low,close,prev_close,turnover. Re-run to resume."""
import csv, gzip, io, json, os, sys, zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote
OUT, Y0 = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2010
sys.argv = [sys.argv[0], OUT]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_fo import BASE, feeds, get


def one(d):
    path = os.path.join(OUT, f"{d}.csv.gz")
    if os.path.exists(path):
        return d, None
    try:
        new = d >= datetime(2024, 7, 8).date()
        s = f"{d:%d%b%Y}".upper()
        raw = get(f"{BASE}/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip" if new else
                  f"{BASE}/historical/EQUITIES/{d:%Y}/{s[2:5]}/cm{s}bhav.csv.zip")
        if raw is None:
            return d, "missing"
        z = zipfile.ZipFile(io.BytesIO(raw))
        c = ("TckrSymb", "ISIN", "OpnPric", "HghPric", "LwPric", "ClsPric", "PrvsClsgPric", "TtlTrfVal") if new else \
            ("SYMBOL", "ISIN", "OPEN", "HIGH", "LOW", "CLOSE", "PREVCLOSE", "TOTTRDVAL")
        rows = [[r.get(k, "") for k in c] for r in csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), "utf-8"))
                if r["SctySrs" if new else "SERIES"].strip() in ("EQ", "BE")]
        with gzip.open(path + ".tmp", "wt") as fh:
            csv.writer(fh).writerows(rows)
        os.replace(path + ".tmp", path)
    except Exception as e:
        return d, f"error {type(e).__name__} {e}"
    return d, None


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    seen = set()
    for a in range(Y0, feeds.day().year + 1, 5):
        r = feeds._get(f"{feeds.UPSTOX}/v3/historical-candle/{quote('NSE_INDEX|Nifty 50', safe='')}/days/1/{min(a + 4, feeds.day().year)}-12-31/{a}-01-01")
        seen |= {feeds.day(x["t"]) for x in feeds._bars(r["data"]["candles"])}
    with ThreadPoolExecutor(4) as ex:
        bad = {str(d): e for d, e in ex.map(one, sorted(seen)) if e}
    print("days", len(seen), "problems", len(bad), dict(list(bad.items())[:20]))
    json.dump(bad, open(os.path.join(OUT, "problems.json"), "w"), indent=1)

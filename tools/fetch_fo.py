"""Download NSE end-of-day F&O data for NIFTY and BANKNIFTY: python3 tools/fetch_fo.py OUT_FOLDER [start_year]
Keeps index rows only, one gzip CSV per day: symbol,type(F/CE/PE),expiry,strike,open,high,low,close,settle,contracts,oi,oi_change
Also saves participant-wise open interest (FII/DII/Pro/Client). Re-run to resume; missing days are listed at the end."""
import csv, gzip, io, json, os, sys, time, urllib.error, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paper_trader import feeds

OUT, Y0 = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2012
BASE = "https://nsearchives.nseindia.com/content"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130 Safari/537.36"}


def get(url):
    for k in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except Exception as e:
            err = e
        time.sleep(2 ** k)
    raise err


def one(d):
    fo, poi = os.path.join(OUT, f"{d}.csv.gz"), os.path.join(OUT, f"{d}.poi.csv")
    try:
        if not os.path.exists(fo):
            new = d >= datetime(2024, 7, 8).date()
            raw = get(f"{BASE}/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip" if new else
                      f"{BASE}/historical/DERIVATIVES/{d:%Y}/{d:%b}/fo{d:%d%b%Y}bhav.csv.zip".replace(f"/{d:%b}/", f"/{d:%b}/".upper())
                      .replace(f"fo{d:%d%b%Y}", "fo" + f"{d:%d%b%Y}".upper()))
            if raw is None:
                return d, "no bhavcopy"
            z = zipfile.ZipFile(io.BytesIO(raw))
            rows = []
            for r in csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), "utf-8")):
                if new:
                    if r["TckrSymb"] not in ("NIFTY", "BANKNIFTY"):
                        continue
                    rows.append([r["TckrSymb"], r["OptnTp"] or "F", r["XpryDt"], r["StrkPric"] or 0, r["OpnPric"], r["HghPric"], r["LwPric"],
                                 r["ClsPric"], r["SttlmPric"], float(r["TtlTradgVol"]), r["OpnIntrst"], r["ChngInOpnIntrst"]])
                elif r["SYMBOL"] in ("NIFTY", "BANKNIFTY"):
                    t = "F" if r["OPTION_TYP"] == "XX" else r["OPTION_TYP"]
                    rows.append([r["SYMBOL"], t, datetime.strptime(r["EXPIRY_DT"], "%d-%b-%Y").date(), r["STRIKE_PR"], r["OPEN"], r["HIGH"],
                                 r["LOW"], r["CLOSE"], r["SETTLE_PR"], r["CONTRACTS"], r["OPEN_INT"], r["CHG_IN_OI"]])
            with gzip.open(fo + ".tmp", "wt") as fh:
                csv.writer(fh).writerows(rows)
            os.replace(fo + ".tmp", fo)
        if not os.path.exists(poi):
            raw = get(f"{BASE}/nsccl/fao_participant_oi_{d:%d%m%Y}.csv")
            if raw is None:
                return d, "no participant OI"
            open(poi, "wb").write(raw)
    except Exception as e:
        return d, f"error {type(e).__name__} {e}"
    return d, None


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    from urllib.parse import quote
    seen = set()
    for a in range(Y0, feeds.day().year + 1, 5):
        b = min(a + 4, feeds.day().year)
        r = feeds._get(f"{feeds.UPSTOX}/v3/historical-candle/{quote('NSE_INDEX|Nifty 50', safe='')}/days/1/{b}-12-31/{a}-01-01")
        seen |= {feeds.day(x["t"]) for x in feeds._bars(r["data"]["candles"])}
    bad = {}
    with ThreadPoolExecutor(4) as ex:
        for i, (d, e) in enumerate(ex.map(one, sorted(seen, reverse=True))):
            if e:
                bad[str(d)] = e
            if i % 250 == 0:
                print(i, d, len(bad), flush=True)
    print("days", len(seen), "problems", len(bad))
    json.dump(bad, open(os.path.join(OUT, "problems.json"), "w"), indent=1)

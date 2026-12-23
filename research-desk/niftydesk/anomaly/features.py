"""One row per trading day of funding, volume and positioning measures.

Everything is computed from an AsOfView. Each feature also carries `available_at`,
the moment its last ingredient became public.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..core.clock import SHORT_SESSIONS
from ..core.store import AsOfView

MIN_DAYS_TO_EXPIRY = 8  # nearer to expiry, the annualised premium is mostly noise

FEATURES = {
    "futures_premium": "Futures premium over NIFTY, % a year (NIFTY's 'funding')",
    "roll_carry": "Next-month over near-month future, % a year",
    "futures_volume": "Futures volume, log of units traded",
    "futures_oi_change": "Change in futures open interest, %",
    "option_volume": "Option volume, log of units traded",
    "put_call_oi": "Put/call open interest, log ratio",
    "fii_net_change": "Change in FII long share of index futures, % points",
    "vix_change": "Change in India VIX, %",
    "btc_funding": "BTC perpetual funding over the last day, % a year",
}
# Measures compared only with days of the same kind (expiry day or not).
SPLIT_BY_EXPIRY = {"futures_volume", "option_volume"}


def _futures(view: AsOfView) -> pd.DataFrame:
    f = view.read("fo_daily", kind="FUT").sort_values(["trade_date", "expiry"])
    f["units"] = f["contracts"] * f["lot_size"].astype(float)
    by_day = f.groupby("trade_date")
    out = pd.DataFrame({
        "volume": by_day["units"].sum(min_count=1), "oi": by_day["oi_units"].sum(),
        "oi_change": by_day["oi_change_units"].sum(), "fut_known": by_day["available_at"].max(),
    })
    f["days"] = (f["expiry"] - f["trade_date"]).dt.days
    f = f[f["days"] >= MIN_DAYS_TO_EXPIRY]
    f["rank"] = f.groupby("trade_date").cumcount()
    for rank, name in ((0, "near"), (1, "next")):
        out[[f"{name}_close", f"{name}_days"]] = (
            f[f["rank"] == rank].set_index("trade_date")[["close", "days"]])
    return out


def _options(view: AsOfView) -> pd.DataFrame:
    o = view.read("fo_daily", kind="OPT", columns=[
        "trade_date", "expiry", "option_type", "contracts", "lot_size", "oi_units", "available_at"])
    o["units"] = o["contracts"] * o["lot_size"].astype(float)
    by_day = o.groupby("trade_date")
    out = pd.DataFrame({
        "opt_volume": by_day["units"].sum(min_count=1), "opt_known": by_day["available_at"].max(),
        "is_expiry": by_day["expiry"].min() == by_day["trade_date"].first(),
    })
    # Contracts expiring today no longer say anything about tomorrow's positions.
    alive = o[o["expiry"] > o["trade_date"]]
    oi = alive.pivot_table(index="trade_date", columns="option_type", values="oi_units", aggfunc="sum")
    out["pcr"] = oi["PE"] / oi["CE"]
    return out


def _daily_funding(view: AsOfView, days: pd.DatetimeIndex) -> pd.DataFrame:
    """Mean of the settlements in the 24 hours up to 21:00 IST each day."""
    f = view.read("crypto_funding").sort_values("funding_time")
    cut = (days + pd.Timedelta(hours=21)).tz_localize("Asia/Kolkata")
    times = pd.DatetimeIndex(f["funding_time"]).tz_convert("UTC")
    cuts = cut.tz_convert("UTC")
    first = times.searchsorted(cuts - pd.Timedelta(days=1), side="right")
    last = times.searchsorted(cuts - pd.Timedelta(minutes=1), side="right")
    total = np.concatenate([[0.0], f["rate"].to_numpy().cumsum()])
    count = last - first
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = np.where(count >= 2, (total[last] - total[first]) / count, np.nan)
    return pd.DataFrame({"value": mean * 3 * 365 * 100, "known": cut}, index=days)


def daily_features(view: AsOfView) -> pd.DataFrame:
    """Long table: trade_date, feature, value, is_expiry, available_at."""
    index = view.read("index_daily").set_index("trade_date")
    nifty = index[index["name"] == "NIFTY 50"]
    if nifty.empty:
        raise ValueError("no history stored; run ingest first")
    vix = index[index["name"] == "INDIA VIX"]
    d = nifty[["close", "available_at"]].rename(columns={"available_at": "index_known"})
    d["vix"] = vix["close"]
    d = d.join(_futures(view)).join(_options(view))
    fii = view.read("participant_oi", participant="FII").set_index("trade_date")
    d["fii_share"] = 100 * fii["fut_index_long"] / (fii["fut_index_long"] + fii["fut_index_short"])
    d["fii_known"] = fii["available_at"]
    d = d.sort_index()

    full_day = ~d.index.isin(pd.to_datetime(sorted(SHORT_SESSIONS)))
    year = 365 * 100
    btc = _daily_funding(view, pd.DatetimeIndex(d.index))
    d["btc_known"] = btc["known"]
    with np.errstate(divide="ignore", invalid="ignore"):
        values = {
            "futures_premium": np.log(d["near_close"] / d["close"]) / d["near_days"] * year,
            "roll_carry": np.log(d["next_close"] / d["near_close"])
                          / (d["next_days"] - d["near_days"]) * year,
            "futures_volume": np.log(d["volume"]).where(full_day),
            "futures_oi_change": 100 * d["oi_change"] / (d["oi"] - d["oi_change"]),
            "option_volume": np.log(d["opt_volume"]).where(full_day),
            "put_call_oi": np.log(d["pcr"]),
            "fii_net_change": d["fii_share"].diff(),
            "vix_change": 100 * d["vix"].pct_change(fill_method=None),
            "btc_funding": btc["value"],
        }
    known = {
        "futures_premium": ["index_known", "fut_known"], "roll_carry": ["fut_known"],
        "futures_volume": ["fut_known"], "futures_oi_change": ["fut_known"],
        "option_volume": ["opt_known"], "put_call_oi": ["opt_known"],
        "fii_net_change": ["fii_known"], "vix_change": ["index_known"], "btc_funding": ["btc_known"],
    }
    parts = [
        pd.DataFrame({
            "trade_date": d.index, "feature": name, "value": value.to_numpy(),
            "is_expiry": d["is_expiry"].eq(True).to_numpy(),
            "available_at": d[known[name]].max(axis=1).to_numpy(),
        }) for name, value in values.items()
    ]
    out = pd.concat(parts, ignore_index=True).replace([np.inf, -np.inf], np.nan)
    return out.dropna(subset=["value", "available_at"]).reset_index(drop=True)

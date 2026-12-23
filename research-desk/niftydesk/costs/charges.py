"""Charges on NIFTY options for an Upstox customer, by the date they applied.

Sources (NSE circulars, at nsearchives.nseindia.com/content/circulars/<name>.pdf):
  STT on sale and exercise   FATAX41919, FATAX56235, FATAX63809, FATAX73524
  Exchange charge and IPFT   FA46730, FA56129, FA64232, FA73061
Not from a primary document: the SEBI fee history (press reports of its March 2019 and
May 2020 decisions), stamp duty and GST rates, and Upstox's brokerage (its price page).

Simplifications, none of which flatters results by a meaningful amount:
  - today's Rs 20 brokerage is used for the whole history
  - stamp duty before July 2020 varied by state; 0.003% on both sides is assumed
  - before October 2024 the exchange charge fell with a broker's volume; the top rate is used
  - an option settled in the money at expiry is charged one brokerage order
"""

from __future__ import annotations

from datetime import date

BROKERAGE = 20.0  # rupees per executed order (one order per leg)
GST = 0.18  # on brokerage, exchange, IPFT and SEBI charges
STAMP = 0.00003  # of premium, buyer only from 1 July 2020
STAMP_BUYER_ONLY = date(2020, 7, 1)
INTRINSIC_STT = date(2019, 9, 1)  # exercise STT was on the full index value before this

# Shares of premium, (from date, rate), newest first.
STT_SALE = ((date(2026, 4, 1), 0.0015), (date(2024, 10, 1), 0.001),
            (date(2023, 4, 1), 0.000625), (date.min, 0.0005))
STT_EXERCISE = ((date(2026, 4, 1), 0.0015), (date.min, 0.00125))
EXCHANGE = (  # transaction charge plus IPFT contribution
    (date(2024, 10, 1), 0.0003553), (date(2023, 4, 1), 0.000505),
    (date(2021, 1, 1), 0.00053), (date.min, 0.0005))
SEBI = ((date(2021, 4, 1), 1e-6), (date(2020, 6, 1), 0.5e-6),
        (date(2019, 4, 1), 1e-6), (date.min, 1.5e-6))


def _rate(table: tuple[tuple[date, float], ...], day: date) -> float:
    return next(rate for start, rate in table if day >= start)


def order_charges(day: date, side: int, price: float, quantity: int) -> float:
    """Rupees charged for buying (+1) or selling (-1) `quantity` units at `price`."""
    value = price * quantity
    serviced = BROKERAGE + value * (_rate(EXCHANGE, day) + _rate(SEBI, day))
    stt = value * _rate(STT_SALE, day) if side < 0 else 0.0
    stamp = value * STAMP if side > 0 or day < STAMP_BUYER_ONLY else 0.0
    return serviced * (1 + GST) + stt + stamp


def expiry_charges(day: date, side: int, intrinsic: float, spot: float, quantity: int) -> float:
    """Rupees charged when an option is left to settle. Nothing if it expires worthless."""
    if intrinsic <= 0:
        return 0.0
    base = intrinsic if day >= INTRINSIC_STT else spot
    stt = base * quantity * _rate(STT_EXERCISE, day) if side > 0 else 0.0
    return BROKERAGE * (1 + GST) + stt

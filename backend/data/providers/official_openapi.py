"""Official TWSE / TPEx OpenAPI: whole-market daily snapshots (prices, P/E-P/B-yield).

One request returns every security of one exchange for the LATEST trading day; there is
no date parameter, so a missed day cannot be fetched here (FinMind fills such gaps).

Units match `daily_prices_raw` / `valuation_daily` as written by the FinMind provider:
volume in shares, turnover in NT$, trade_count = number of trades. OHLC are NULL and
has_price = 0 on days without a trade ("" on TWSE, "----" on TPEx).
P/E is NULL when the exchange publishes none (loss-making or no earnings: "" on TWSE,
"N/A" on TPEx).
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable

import pandas as pd
import requests

from backend.config.data_sources import OFFICIAL_SNAPSHOT_ENDPOINTS
from backend.core.retry import TransientError, retry

log = logging.getLogger(__name__)

SOURCES = {"TWSE": "twse_openapi", "TPEX": "tpex_openapi"}

# exchange -> column names in the raw JSON
_PRICE_COLS = {
    "TWSE": {"code": "Code", "open": "OpeningPrice", "high": "HighestPrice", "low": "LowestPrice",
             "close": "ClosingPrice", "volume": "TradeVolume", "turnover": "TradeValue", "trades": "Transaction"},
    "TPEX": {"code": "SecuritiesCompanyCode", "open": "Open", "high": "High", "low": "Low", "close": "Close",
             "volume": "TradingShares", "turnover": "TransactionAmount", "trades": "TransactionNumber"},
}
_PER_COLS = {
    "TWSE": {"code": "Code", "per": "PEratio", "pbr": "PBratio", "dividend_yield": "DividendYield"},
    "TPEX": {"code": "SecuritiesCompanyCode", "per": "PriceEarningRatio", "pbr": "PriceBookRatio",
             "dividend_yield": "YieldRatio"},
}


class SnapshotError(Exception):
    """The response cannot be used (unexpected shape, several dates, ...)."""


def roc_date(s: str) -> str:
    """'1151207' -> '2026-12-07' (ROC year = Gregorian - 1911)."""
    s = str(s).strip()
    if not s.isdigit() or len(s) not in (6, 7):
        raise SnapshotError(f"unexpected ROC date {s!r}")
    return dt.date(int(s[:-4]) + 1911, int(s[-4:-2]), int(s[-2:])).isoformat()


def num(s) -> float | None:
    """'1,234.50' -> 1234.5; '', '--', '----', 'N/A' -> None."""
    s = str(s if s is not None else "").replace(",", "").strip()
    if s in ("", "N/A") or set(s) <= {"-"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def snapshot_date(rows: list[dict]) -> str:
    dates = {r.get("Date") for r in rows}
    if len(dates) != 1 or None in dates:
        raise SnapshotError(f"expected one Date in the snapshot, got {sorted(map(str, dates))[:5]}")
    return roc_date(dates.pop())


def normalize_prices(rows: list[dict], exchange: str) -> pd.DataFrame:
    c = _PRICE_COLS[exchange]
    date = snapshot_date(rows)
    out = []
    for r in rows:
        o, h, lo, cl = (num(r.get(c[k])) for k in ("open", "high", "low", "close"))
        has = cl is not None and cl > 0 and not all(v in (None, 0) for v in (o, h, lo, cl))
        out.append({
            "stock_id": str(r[c["code"]]).strip(), "date": date,
            "open": o if has else None, "high": h if has else None, "low": lo if has else None,
            "close": cl if has else None,
            "volume": int(num(r.get(c["volume"])) or 0), "turnover": float(num(r.get(c["turnover"])) or 0.0),
            "trade_count": int(num(r.get(c["trades"])) or 0), "has_price": int(has), "source": SOURCES[exchange],
        })
    df = pd.DataFrame(out)
    return df.astype(object).where(df.notna(), None)


def price_changes(rows: list[dict], exchange: str) -> pd.DataFrame:
    """Close and the exchange's own 漲跌 (Change) per stock, for the corporate-action radar.

    `change` is the numeric value (None if not a number); `change_text` keeps the raw string so a
    marker such as the 'X' TWSE prints on ex-rights days (e.g. 'X0.00') is not lost.
    """
    c = _PRICE_COLS[exchange]
    out = []
    for r in rows:
        text = str(r.get("Change", "") or "").strip()
        out.append({"stock_id": str(r[c["code"]]).strip(), "close": num(r.get(c["close"])),
                    "change": num(text.removeprefix("+")), "change_text": text})
    return pd.DataFrame(out, columns=["stock_id", "close", "change", "change_text"])


def _positive(v: float | None) -> float | None:
    return v if v is not None and v > 0 else None


def normalize_valuation(rows: list[dict], exchange: str) -> pd.DataFrame:
    """P/E <= 0 (or missing) is stored as NULL: there is no meaningful P/E without positive earnings."""
    c = _PER_COLS[exchange]
    date = snapshot_date(rows)
    df = pd.DataFrame([{"stock_id": str(r[c["code"]]).strip(), "date": date,
                        "per": _positive(num(r.get(c["per"]))), "pbr": num(r.get(c["pbr"])),
                        "dividend_yield": num(r.get(c["dividend_yield"])), "source": SOURCES[exchange]}
                       for r in rows])
    return df.astype(object).where(df.notna(), None)


class OfficialOpenAPI:
    """Fetches the four whole-market snapshot endpoints (4 requests per day in total)."""

    name = "official_openapi"

    def __init__(self, session: requests.Session | None = None, min_interval: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "taiwan-quant-research (personal research)")
        self.session.headers.setdefault("Accept", "application/json")
        self.min_interval, self._sleep, self._last = min_interval, sleep, 0.0

    def fetch(self, exchange: str, kind: str) -> tuple[list[dict], int]:
        url = OFFICIAL_SNAPSHOT_ENDPOINTS[(exchange, kind)]

        def once() -> tuple[list[dict], int]:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.session.get(url, timeout=60)
            except (requests.ConnectionError, requests.Timeout) as exc:
                raise TransientError(str(exc)) from exc
            if r.status_code >= 500 or r.status_code == 429:
                raise TransientError(f"HTTP {r.status_code}")
            if r.status_code != 200:
                raise SnapshotError(f"{url}: HTTP {r.status_code}")
            body = r.json()
            if not isinstance(body, list):
                raise SnapshotError(f"{url}: expected a JSON list, got {type(body).__name__}")
            return body, r.status_code

        return retry(once, attempts=4, sleep=self._sleep)

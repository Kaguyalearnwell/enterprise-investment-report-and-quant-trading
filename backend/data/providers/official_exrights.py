"""Official ex-rights / ex-dividend result lists for a DATE RANGE (verified 2026-12-08).

* TWSE 除權除息計算結果表 (TWT49U):  www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate=YYYYMMDD&endDate=YYYYMMDD
  "no data" is {"stat": "很抱歉，沒有符合條件的資料!"}. The www.twse.com.tw site sometimes answers rapid
  requests with an HTML security page or a bare HTTP 307; both are treated as transient errors and
  retried after a pause.
* TPEx 除權除息計算結果表 (exDailyQ): www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?startDate=YYYY/MM/DD&endDate=...
  "no data" is an empty tables[0].data.

Both lists include ETFs; callers keep only common stocks. These lists are used to decide WHICH
stocks need their corporate actions refreshed from FinMind; they are not written to
corporate_actions themselves (FinMind remains the single source of that table).
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import time
from collections.abc import Callable

import pandas as pd
import requests

from backend.core.retry import TransientError, retry
from backend.data.providers.official_openapi import SnapshotError, num

log = logging.getLogger(__name__)

TWSE_TWT49U_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
TPEX_EXDAILYQ_URL = "https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ"
DETECTORS = {"TWSE": "twse_twt49u", "TPEX": "tpex_exdailyq"}
MAX_DAYS_PER_REQUEST = 31
COLUMNS = ["stock_id", "ex_date", "exchange", "detector", "kind", "before_close", "reference_price", "value"]


def roc_any(s: str) -> str:
    """'115年11月02日' or '115/11/05' -> '2026-11-02' / '2026-11-05'."""
    parts = re.findall(r"\d+", str(s))
    if len(parts) != 3:
        raise SnapshotError(f"unexpected ROC date {s!r}")
    y, m, d = (int(p) for p in parts)
    return dt.date(y + 1911, m, d).isoformat()


def parse_twse(body: dict) -> pd.DataFrame:
    if body.get("stat") != "OK":
        if "沒有符合條件" in str(body.get("stat", "")):
            return pd.DataFrame(columns=COLUMNS)
        raise SnapshotError(f"TWT49U: unexpected stat {body.get('stat')!r}")
    i = {f: k for k, f in enumerate(body["fields"])}
    return pd.DataFrame([{
        "stock_id": str(r[i["股票代號"]]).strip(), "ex_date": roc_any(r[i["資料日期"]]), "exchange": "TWSE",
        "detector": DETECTORS["TWSE"], "kind": str(r[i["權/息"]]).strip(),
        "before_close": num(r[i["除權息前收盤價"]]), "reference_price": num(r[i["除權息參考價"]]),
        "value": num(r[i["權值+息值"]]),
    } for r in body.get("data") or []], columns=COLUMNS)


def parse_tpex(body: dict) -> pd.DataFrame:
    tables = body.get("tables")
    if not isinstance(tables, list) or not tables:
        raise SnapshotError("exDailyQ: no 'tables' in the response")
    t = tables[0]
    i = {f: k for k, f in enumerate(t["fields"])}
    return pd.DataFrame([{
        "stock_id": str(r[i["代號"]]).strip(), "ex_date": roc_any(r[i["除權息日期"]]), "exchange": "TPEX",
        "detector": DETECTORS["TPEX"], "kind": str(r[i["權/息"]]).strip().removeprefix("除"),
        "before_close": num(r[i["除權息前收盤價"]]), "reference_price": num(r[i["除權息參考價"]]),
        "value": num(r[i["權值+息值"]]),
    } for r in t.get("data") or []], columns=COLUMNS)


class OfficialExRights:
    name = "official_exrights"

    def __init__(self, session: requests.Session | None = None, min_interval: float = 4.0,
                 sleep: Callable[[float], None] = time.sleep):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "Mozilla/5.0 (taiwan-quant-research; personal research)")
        self.min_interval, self._sleep, self._last = min_interval, sleep, 0.0

    def _get(self, url: str, params: dict) -> dict:
        def once() -> dict:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.session.get(url, params=params, timeout=60)
            except (requests.ConnectionError, requests.Timeout) as exc:
                raise TransientError(str(exc)) from exc
            if r.status_code >= 500 or r.status_code == 429 or 300 <= r.status_code < 400:
                raise TransientError(f"HTTP {r.status_code}")      # the TWSE CDN sometimes answers 307 (no Location)
            if r.status_code != 200:
                raise SnapshotError(f"{url}: HTTP {r.status_code}")
            try:
                return r.json()
            except ValueError as exc:      # HTML security page on rapid requests
                raise TransientError(f"{url}: non-JSON response (rate limited?)") from exc

        return retry(once, attempts=4, base_delay=15.0, sleep=self._sleep)

    def fetch(self, exchange: str, start: str, end: str) -> pd.DataFrame:
        """All ex-rights / ex-dividend results with ex date in [start, end] (ISO dates)."""
        out, s = [], dt.date.fromisoformat(start)
        last = dt.date.fromisoformat(end)
        while s <= last:
            e = min(last, s + dt.timedelta(days=MAX_DAYS_PER_REQUEST - 1))
            if exchange == "TWSE":
                body = self._get(TWSE_TWT49U_URL, {"startDate": s.strftime("%Y%m%d"), "endDate": e.strftime("%Y%m%d"),
                                                   "response": "json"})
                out.append(parse_twse(body))
            else:
                body = self._get(TPEX_EXDAILYQ_URL, {"startDate": s.strftime("%Y/%m/%d"),
                                                     "endDate": e.strftime("%Y/%m/%d"), "response": "json"})
                out.append(parse_tpex(body))
            s = e + dt.timedelta(days=1)
        return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=COLUMNS)

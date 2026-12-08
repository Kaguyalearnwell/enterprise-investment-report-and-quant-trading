"""Corporate-action radar: refresh FinMind corporate actions only for stocks that had an event.

`download dividends --all` asks FinMind once per stock (~2,200 requests, ~4 h on the free tier)
although only a handful of stocks go ex-rights / ex-dividend in a normal week. The radar finds
those stocks first, without FinMind:

1. Official lists (one request per exchange per 31 days, any date range):
   TWSE 除權除息計算結果表 (TWT49U) and TPEx 除權除息計算結果表 (exDailyQ).
2. Price-change discrepancy, computed during `snapshot` at no extra request: on a normal day
   close − previous close equals the exchange's own 漲跌. On an ex-rights / ex-dividend day,
   capital reduction or split it does not (or the change carries a marker such as TWSE's
   'X0.00'), so the stock is flagged even if it is missing from both lists.

Each event is stored in `corporate_action_events`. `resolve` then downloads FinMind dividends
(and, for discrepancy events, capital reductions) for the flagged stocks only, and marks an
event resolved when `corporate_actions` holds a row for that stock on that ex date. FinMind
may publish an event a few days late, so an unresolved event is retried on later runs and
reported as 'unresolved' after `max_attempts`. FinMind stays the only writer of
corporate_actions, so adjusted prices keep one consistent source.
"""
from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import pandas as pd
import requests

from backend.core.retry import TransientError
from backend.data.collectors.downloader import default_as_of
from backend.data.providers.official_exrights import OfficialExRights
from backend.data.providers.official_openapi import SnapshotError
from backend.database.db_manager import DatabaseManager, utc_now

log = logging.getLogger(__name__)

SCAN_LOG = "official_exrights"          # data_download_log dataset; stock_id = exchange
FIRST_SCAN_DAYS = 60                    # window of the very first scan
RESCAN_OVERLAP_DAYS = 3                 # each scan starts a few days before the last one ended
GAP_TOLERANCE = 0.001                   # prices have at most 2 decimals; any real gap is >= 0.01


@dataclass
class RadarResult:
    scanned: dict[str, tuple[str, str]] = field(default_factory=dict)   # exchange -> (start, end)
    listed: int = 0                     # common-stock events in the official lists (window)
    new_events: int = 0
    pending: list[str] = field(default_factory=list)                    # "sid ex_date detector"
    preview: list[tuple[str, str, str]] = field(default_factory=list)   # dry run: events a real run would add
    would_fetch: list[str] = field(default_factory=list)                # dry run: stocks a real run would request
    fetched_stocks: list[str] = field(default_factory=list)
    resolved: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    processed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class ExRightsRadar:
    def __init__(self, db: DatabaseManager, api: OfficialExRights | None = None, as_of: str | None = None):
        self.db, self.api = db, api or OfficialExRights()
        self.as_of = as_of or default_as_of()

    # ---- 1. official lists ------------------------------------------------------------------
    def scan(self, res: RadarResult, exchanges: Sequence[str] = ("TWSE", "TPEX"), dry_run: bool = False) -> None:
        commons = self._commons()
        for ex in exchanges:
            last = self.db.read_sql("SELECT MAX(end_date) AS d FROM data_download_log WHERE dataset=? AND stock_id=? "
                                    "AND status='success'", (SCAN_LOG, ex))["d"].iloc[0]
            start = (_shift(last, -RESCAN_OVERLAP_DAYS) if last else _shift(self.as_of, -FIRST_SCAN_DAYS))
            end = self.as_of
            try:
                df = self.api.fetch(ex, start, end)
            except (TransientError, SnapshotError, requests.RequestException) as exc:   # the other exchange still runs
                res.errors.append(f"{ex} official list {start}..{end}: {exc}")
                log.error("%s ex-rights list failed: %s", ex, exc)
                continue
            res.scanned[ex] = (start, end)
            df = df[df["stock_id"].isin(commons.get(ex, set()))]
            res.listed += len(df)
            if not dry_run:
                res.new_events += self._insert_events(df.drop(columns=["exchange"]))
                self.db.log_download(SCAN_LOG, ex, start, end, "success", row_count=len(df))
            else:
                known = self._event_keys()
                new = [(r.stock_id, r.ex_date, r.detector) for r in df.itertuples()
                       if (r.stock_id, r.ex_date, r.detector) not in known]
                res.new_events += len(new)
                res.preview += new

    # ---- 2. price-change discrepancy (called from snapshot) ----------------------------------
    def record_discrepancies(self, exchange: str, date: str, changes: pd.DataFrame) -> list[str]:
        """Flag common stocks whose close − previous close differs from the exchange's 漲跌."""
        prev_date = self.db.read_sql("SELECT MAX(date) AS d FROM daily_prices_raw WHERE date < ? AND has_price = 1",
                                     (date,))["d"].iloc[0]
        if prev_date is None:
            return []
        prev = self.db.read_sql("SELECT stock_id, close AS prev_close FROM daily_prices_raw WHERE date = ? "
                                "AND has_price = 1", (prev_date,))
        df = changes.merge(prev, on="stock_id")
        df = df[df["stock_id"].isin(self._commons().get(exchange, set())) & df["close"].notna()]
        rows = []
        for r in df.itertuples():
            marker = bool(r.change_text) and r.change is None and not set(r.change_text) <= {"-"}
            gap = None if r.change is None else round((r.close - r.prev_close) - r.change, 4)
            if marker or "X" in r.change_text.upper() or (gap is not None and abs(gap) > GAP_TOLERANCE):
                rows.append({"stock_id": r.stock_id, "ex_date": date, "detector": "price_discrepancy", "kind": None,
                             "before_close": float(r.prev_close), "reference_price": None, "value": gap,
                             "detail": f"close {r.close} prev_close {r.prev_close} ({prev_date}) change {r.change_text!r}"})
        if rows:
            self._insert_events(pd.DataFrame(rows))
        return [r["stock_id"] for r in rows]

    # ---- 3. resolve through FinMind ------------------------------------------------------------
    def resolve(self, res: RadarResult, fetch: Callable[[str, str, str, bool], None],
                process: Callable[[list[str]], object] | None = None, max_attempts: int = 5,
                dry_run: bool = False) -> None:
        """fetch(stock_id, start, end, with_capital_reductions) downloads FinMind corporate actions."""
        ev = self.db.read_sql("SELECT stock_id, ex_date, detector, attempts FROM corporate_action_events "
                              "WHERE status = 'pending' AND ex_date <= ? ORDER BY stock_id, ex_date", (self.as_of,))
        if dry_run:
            ev = pd.concat([ev, pd.DataFrame([(s, d, k, 0) for s, d, k in res.preview if d <= self.as_of],
                                             columns=ev.columns)], ignore_index=True).sort_values(["stock_id", "ex_date"])
            res.would_fetch = sorted(sid for sid, g in ev.groupby("stock_id") if not self._all_present(sid, g))
        res.pending = [f"{r.stock_id} {r.ex_date} {r.detector}" for r in ev.itertuples()]
        if dry_run or ev.empty:
            return
        changed: set[str] = set()
        for sid, g in ev.groupby("stock_id"):
            if not self._all_present(sid, g):
                start = _shift(g["ex_date"].min(), -7)
                try:
                    fetch(sid, start, self.as_of, bool((g["detector"] == "price_discrepancy").any()))
                    res.fetched_stocks.append(sid)
                except (RuntimeError, TransientError) as exc:     # quota / network: retry next run, no attempt used
                    res.errors.append(f"{sid} FinMind: {exc}")
                    continue
            for r in g.itertuples():
                key = f"{sid} {r.ex_date} {r.detector}"
                if self._present(sid, r.ex_date):
                    self._set_status(sid, r.ex_date, r.detector, "resolved", r.attempts + 1)
                    res.resolved.append(key)
                    changed.add(sid)
                elif r.attempts + 1 >= max_attempts:
                    self._set_status(sid, r.ex_date, r.detector, "unresolved", r.attempts + 1)
                    res.unresolved.append(key)
                else:
                    self._set_status(sid, r.ex_date, r.detector, "pending", r.attempts + 1)
        if process and changed:
            process(sorted(changed))
            res.processed = sorted(changed)

    # ---- helpers ------------------------------------------------------------------------------
    def _commons(self) -> dict[str, set[str]]:
        m = self.db.read_sql("SELECT stock_id, exchange FROM security_master WHERE security_type = 'common'")
        return {ex: set(g["stock_id"]) for ex, g in m.groupby("exchange")}

    def _event_keys(self) -> set[tuple[str, str, str]]:
        k = self.db.read_sql("SELECT stock_id, ex_date, detector FROM corporate_action_events")
        return set(zip(k["stock_id"], k["ex_date"], k["detector"]))

    def _insert_events(self, df: pd.DataFrame) -> int:
        """Insert events not seen before; an existing event keeps its status and attempts."""
        if df.empty:
            return 0
        known = self._event_keys()
        new = df[[(r.stock_id, r.ex_date, r.detector) not in known for r in df.itertuples()]]
        if new.empty:
            return 0
        if "detail" not in new:
            new = new.assign(detail=None)
        self.db.upsert("corporate_action_events", new.assign(status="pending", attempts=0, detected_at=utc_now(),
                                                             resolved_at=None), track_revisions=False)
        return len(new)

    def _present(self, sid: str, ex_date: str) -> bool:
        return not self.db.read_sql("SELECT 1 FROM corporate_actions WHERE stock_id = ? AND ex_date = ? LIMIT 1",
                                    (sid, ex_date)).empty

    def _all_present(self, sid: str, g: pd.DataFrame) -> bool:
        return all(self._present(sid, d) for d in g["ex_date"])

    def _set_status(self, sid: str, ex_date: str, detector: str, status: str, attempts: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE corporate_action_events SET status = ?, attempts = ?, resolved_at = ? "
                         "WHERE stock_id = ? AND ex_date = ? AND detector = ?",
                         (status, attempts, utc_now() if status == "resolved" else None, sid, ex_date, detector))


def _shift(d: str, days: int) -> str:
    return (dt.date.fromisoformat(d) + dt.timedelta(days=days)).isoformat()


def format_radar(res: RadarResult, dry_run: bool = False) -> str:
    lines = [("[dry-run] " if dry_run else "") + "official lists: " +
             (", ".join(f"{ex} {s}..{e}" for ex, (s, e) in res.scanned.items()) or "none scanned") +
             f" | common-stock events {res.listed} | new {res.new_events}"]
    lines.append(f"pending events (ex date <= as_of): {len(res.pending)}")
    lines += [f"    {p}" for p in res.pending[:40]]
    if dry_run:
        lines.append(f"would request FinMind for {len(res.would_fetch)} stocks (others are already in "
                     f"corporate_actions): {' '.join(res.would_fetch)}")
    else:
        lines.append(f"FinMind requests for {len(res.fetched_stocks)} stocks: {' '.join(res.fetched_stocks)}")
        lines.append(f"resolved {len(res.resolved)} | unresolved (gave up) {len(res.unresolved)} | "
                     f"re-processed {len(res.processed)} stocks")
        lines += [f"    unresolved {u}" for u in res.unresolved]
    lines += [f"    error {e}" for e in res.errors]
    return "\n".join(lines)

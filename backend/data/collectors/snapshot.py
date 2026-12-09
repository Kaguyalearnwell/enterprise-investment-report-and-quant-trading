"""Daily after-close update from the official TWSE / TPEx OpenAPI (4 requests for the whole market).

Replaces the per-stock FinMind calls for the newest day of prices and P/E-P/B. FinMind
stays the source of history and of anything the snapshot cannot give (missed days,
dividends, fundamentals).

Rules
-----
* Only common stocks already in `security_master` on the same exchange are written;
  ETFs, warrants and codes unknown to the master are counted and skipped.
* The snapshot day must not be later than `as_of` (before 18:00 Taipei the day is
  treated as provisional, as for FinMind).
* Calendar: `download reference` loads `trading_calendar` only up to the day it ran.
  - snapshot day inside the loaded calendar: must be listed there (else a holiday: refused);
  - snapshot day after the loaded calendar: accepted on a weekday, because the exchange
    published closing quotes for it. It is added to the calendar only when it is the next
    weekday after the last loaded day (so no unknown day is skipped); otherwise the
    calendar is left for `download reference`.
* A row that already exists from another source (FinMind) is never overwritten; it is
  only compared, so `--dry-run` doubles as a cross-check between the two sources.
* Coverage is written to `data_download_log` under the FinMind dataset names
  (TaiwanStockPrice / TaiwanStockPER) ONLY when the stock's logged coverage already
  reaches the previous trading day. Otherwise the gap stays visible to the FinMind
  incremental download (`download prices --all`), which then fetches the missing days.
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from backend.data.collectors.downloader import DATASETS, default_as_of
from backend.data.collectors.exrights import ExRightsRadar
from backend.data.providers.official_openapi import (
    SOURCES,
    OfficialOpenAPI,
    SnapshotError,
    normalize_prices,
    normalize_valuation,
    price_changes,
)
from backend.database.db_manager import DatabaseManager, utc_now

log = logging.getLogger(__name__)

KINDS = {
    # kind: (target table, FinMind dataset name in data_download_log, compared columns, tolerance)
    "prices": ("daily_prices_raw", DATASETS["prices"][2], ("close", "volume"), 1e-6),
    "per": ("valuation_daily", DATASETS["per"][2], ("per", "pbr", "dividend_yield"), 0.0051),
}


@dataclass
class SnapshotResult:
    exchange: str
    kind: str
    status: str = "ok"                 # ok | dry_run | too_early | not_trading_day | failed
    date: str | None = None
    message: str = ""
    rows_in_snapshot: int = 0
    common_matched: int = 0            # common stocks of this exchange found in the snapshot
    not_in_master: int = 0             # codes unknown to security_master (skipped)
    other_types: int = 0               # ETF / warrant / other exchange (skipped)
    inserted: int = 0
    updated: int = 0
    kept_existing: int = 0             # rows from another source left untouched
    coverage_logged: int = 0
    gap_not_logged: int = 0            # older days missing: left for the FinMind incremental download
    calendar_note: str = ""
    flagged: list[str] = field(default_factory=list)   # price-change discrepancies -> corporate_action_events
    compared: int = 0
    mismatches: list[str] = field(default_factory=list)
    unknown_codes: list[str] = field(default_factory=list)


class SnapshotUpdater:
    def __init__(self, db: DatabaseManager, api: OfficialOpenAPI | None = None, raw_dir: Path | None = None,
                 as_of: str | None = None):
        self.db, self.api, self.raw_dir = db, api or OfficialOpenAPI(), raw_dir
        self.as_of = as_of or default_as_of()

    def run(self, kinds=("prices", "per"), exchanges=("TWSE", "TPEX"), dry_run: bool = False) -> list[SnapshotResult]:
        out = []
        for ex in exchanges:
            for kind in kinds:
                try:
                    out.append(self.update(ex, kind, dry_run))
                except SnapshotError as exc:
                    log.error("%s %s snapshot failed: %s", ex, kind, exc)
                    out.append(SnapshotResult(ex, kind, status="failed", message=str(exc)))
        return out

    # ------------------------------------------------------------------------------------
    def update(self, exchange: str, kind: str, dry_run: bool = False) -> SnapshotResult:
        table, log_name, cols, tol = KINDS[kind]
        res = SnapshotResult(exchange, kind)
        raw, http_status = self.api.fetch(exchange, kind)
        res.rows_in_snapshot = len(raw)
        if not raw:
            raise SnapshotError("empty response")
        df = normalize_prices(raw, exchange) if kind == "prices" else normalize_valuation(raw, exchange)
        date = res.date = str(df["date"].iloc[0])
        self._archive(exchange, kind, date, http_status, raw)

        if date > self.as_of:
            res.status = "too_early"
            res.message = (f"snapshot is for {date}, later than as_of {self.as_of}: the day counts as final only "
                           f"after 18:00 Taipei time; run again after 18:00")
            return res
        in_calendar = self._check_calendar(res, date, dry_run)
        if res.status == "not_trading_day":
            return res

        master = self.db.read_sql("SELECT stock_id, exchange, security_type FROM security_master")
        m = df.merge(master, on="stock_id", how="left")
        known = m["exchange"].notna()
        res.not_in_master = int((~known).sum())
        res.unknown_codes = sorted(m.loc[~known, "stock_id"])[:20]
        keep = known & (m["exchange"] == exchange) & (m["security_type"] == "common")
        res.other_types = int((known & ~keep).sum())
        df = df[keep.to_numpy()].reset_index(drop=True)
        res.common_matched = len(df)

        existing = self.db.read_sql(f"SELECT stock_id, source, {', '.join(cols)} FROM {table} WHERE date = ?", (date,))
        self._compare(res, df, existing, cols, tol, kind)
        own = existing["source"] == SOURCES[exchange]
        foreign = set(existing.loc[~own, "stock_id"])
        res.kept_existing = int(df["stock_id"].isin(foreign).sum())
        write = df[~df["stock_id"].isin(foreign)]
        if dry_run:
            res.status = "dry_run"
            res.message = f"would write {len(write)} rows; nothing written"
            return res
        if not write.empty:
            up = self.db.upsert(table, write.assign(ingested_at=utc_now()))
            res.inserted, res.updated = up.inserted, up.updated
            if kind == "prices":
                self._update_price_spans(write["stock_id"].tolist())
        if kind == "prices":
            res.flagged = ExRightsRadar(self.db, api=None, as_of=self.as_of).record_discrepancies(
                exchange, date, price_changes(raw, exchange))
        self._log_coverage(res, write["stock_id"].tolist(), log_name, date, http_status, in_calendar)
        return res

    def _check_calendar(self, res: SnapshotResult, date: str, dry_run: bool) -> bool:
        """True when `date` is (now) in trading_calendar; sets status not_trading_day when refused."""
        row = self.db.read_sql("SELECT is_trading_day FROM trading_calendar WHERE exchange='TWSE' AND date=?", (date,))
        if not row.empty:
            if int(row["is_trading_day"].iloc[0]) == 1:
                return True
            res.status, res.message = "not_trading_day", f"{date} is marked as a non-trading day in trading_calendar"
            return False
        cal_max = self.db.read_sql("SELECT MAX(date) AS d FROM trading_calendar WHERE exchange='TWSE' "
                                   "AND is_trading_day=1")["d"].iloc[0]
        if cal_max is None:
            res.status, res.message = "not_trading_day", "trading_calendar is empty: run `download reference` first"
            return False
        if date <= cal_max:
            res.status, res.message = "not_trading_day", f"{date} is not in trading_calendar (holiday)"
            return False
        if dt.date.fromisoformat(date).weekday() >= 5:
            res.status = "not_trading_day"
            res.message = f"{date} is a weekend day after the loaded calendar ({cal_max}): run `download reference`"
            return False
        if _next_weekday(cal_max) != date:
            res.calendar_note = (f"trading_calendar is loaded only to {cal_max}; {date} accepted from the exchange's "
                                 f"own snapshot, calendar not extended (run `download reference` to fill it)")
            return False
        res.calendar_note = f"{date} added to trading_calendar (next weekday after {cal_max}; exchange snapshot)"
        if dry_run:
            res.calendar_note = res.calendar_note.replace("added to", "would be added to")
            return False
        now = utc_now()
        self.db.upsert("trading_calendar", [{"date": date, "exchange": ex, "is_trading_day": 1, "session_type": "regular",
                                             "source": SOURCES[res.exchange], "ingested_at": now}
                                            for ex in ("TWSE", "TPEX")])
        return True

    # ------------------------------------------------------------------------------------
    @staticmethod
    def _compare(res: SnapshotResult, df: pd.DataFrame, existing: pd.DataFrame, cols, tol: float, kind: str) -> None:
        """Snapshot vs rows already in the database for the same day (normally FinMind)."""
        both = df.merge(existing, on="stock_id", suffixes=("", "_db"))
        res.compared = len(both)
        for _, r in both.iterrows():
            bad = []
            for c in cols:
                a, b = r[c], r[f"{c}_db"]
                a = None if a is None or pd.isna(a) else float(a)
                b = None if b is None or pd.isna(b) else float(b)
                if c in ("per", "dividend_yield"):    # "no P/E" / "no dividend" is NULL on TWSE, 0 in FinMind
                    a, b = (a or None), (b or None)
                if (a is None) != (b is None) or (a is not None and abs(a - b) > tol):
                    bad.append(f"{c} {a} vs {b}")
            if bad:
                res.mismatches.append(f"{r['stock_id']}: " + "; ".join(bad) + f" (db source {r['source_db']})")

    def _log_coverage(self, res: SnapshotResult, stock_ids: list[str], log_name: str, date: str,
                      http_status: int, in_calendar: bool) -> None:
        prev = self.db.read_sql("SELECT MAX(date) AS d FROM trading_calendar WHERE exchange='TWSE' AND is_trading_day=1 "
                                "AND date < ?", (date,))["d"].iloc[0]
        if not in_calendar:
            # Days between the loaded calendar and `date` are unknown: require coverage up to the previous
            # weekday (a holiday there only makes this stricter, never hides a gap).
            prev = max(p for p in (prev, _prev_weekday(date)) if p is not None)
        cov = self.db.read_sql("SELECT stock_id, MAX(end_date) AS cov_end FROM data_download_log WHERE dataset = ? "
                               "AND status IN ('success','empty') GROUP BY stock_id", (log_name,))
        cov_end = dict(zip(cov["stock_id"], cov["cov_end"]))
        for sid in stock_ids:
            end = cov_end.get(sid)
            if end is not None and prev is not None and end >= prev:
                self.db.log_download(log_name, sid, date, date, "success", row_count=1, http_status=http_status)
                res.coverage_logged += 1
            else:
                res.gap_not_logged += 1

    def _update_price_spans(self, stock_ids: list[str]) -> None:
        with self.db.transaction() as conn:
            conn.executemany(
                """UPDATE security_master SET
                       first_price_date = (SELECT MIN(date) FROM daily_prices_raw WHERE stock_id = ? AND has_price = 1),
                       last_price_date  = (SELECT MAX(date) FROM daily_prices_raw WHERE stock_id = ? AND has_price = 1)
                   WHERE stock_id = ?""", [(s, s, s) for s in stock_ids])

    def _archive(self, exchange: str, kind: str, date: str, http_status: int, raw: list[dict]) -> None:
        if self.raw_dir is None:
            return
        path = self.raw_dir / self.api.name / f"{exchange}_{kind}" / f"{date}.json.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump({"exchange": exchange, "kind": kind, "date": date, "downloaded_at": utc_now(),
                       "http_status": http_status, "data": raw}, fh, ensure_ascii=False)


def _next_weekday(d: str) -> str:
    x = dt.date.fromisoformat(d) + dt.timedelta(days=1)
    while x.weekday() >= 5:
        x += dt.timedelta(days=1)
    return x.isoformat()


def _prev_weekday(d: str) -> str:
    x = dt.date.fromisoformat(d) - dt.timedelta(days=1)
    while x.weekday() >= 5:
        x -= dt.timedelta(days=1)
    return x.isoformat()


def format_results(results: list[SnapshotResult]) -> str:
    lines = []
    for r in results:
        lines.append(f"[{r.exchange} {r.kind}] {r.status} date={r.date} snapshot={r.rows_in_snapshot} "
                     f"common={r.common_matched} inserted={r.inserted} updated={r.updated} "
                     f"kept_existing={r.kept_existing} coverage_logged={r.coverage_logged} "
                     f"gap_not_logged={r.gap_not_logged} not_in_master={r.not_in_master} "
                     f"compared={r.compared} mismatches={len(r.mismatches)}")
        if r.message:
            lines.append(f"    {r.message}")
        if r.calendar_note:
            lines.append(f"    calendar: {r.calendar_note}")
        for x in r.mismatches[:10]:
            lines.append(f"    mismatch {x}")
        if r.flagged:
            lines.append(f"    possible corporate action (close - prev close != exchange change), queued for "
                         f"`download dividends --incremental`: {' '.join(r.flagged[:30])}")
        if r.unknown_codes:
            lines.append(f"    not in security_master (first 20): {' '.join(r.unknown_codes)}")
    return "\n".join(lines)

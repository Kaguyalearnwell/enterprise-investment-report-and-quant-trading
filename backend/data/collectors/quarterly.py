"""Quarterly statements on a schedule: download only what the latest filing deadline made due.

Run weekly (``download quarterly``). Each quarter has two passes per stock and dataset:

* first pass  - from the first trading day after the statutory deadline (Q1 05-15, Q2 08-14, Q3 11-14,
  annual 03-31; ``[fundamentals]`` in the strategy config), when every on-time filing is usable;
* second pass - from 28 days later, for statements filed late or restated soon after.

A stock is due when its last covered request ('success' / 'empty'; 'partial' does not count) ends
before the pass date. Outside those windows nothing is due and the command returns at once, so the
weekly job costs no FinMind requests most weeks. A run cut short resumes with the stocks still due.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from backend.data.collectors.downloader import DATASETS, Downloader, RunSummary
from backend.data.normalizers.availability import Calendar
from backend.database.db_manager import DatabaseManager

QUARTERLY_DATASETS = ("income", "balance", "cashflow", "dividend_policy")
SECOND_PASS_DAYS = 28


@dataclass
class QuarterlyPlan:
    deadline: str | None = None     # latest statutory deadline whose next trading day is loaded
    usable_from: str | None = None  # first trading day after it
    target: str | None = None       # pass date: stocks covered only before it are due
    second_pass: bool = False
    due: dict[str, list[str]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(len(v) for v in self.due.values())


def deadlines(year: int, cfg: dict) -> list[str]:
    return [f"{year}-{cfg['annual_deadline']}"] + [f"{year}-{q}" for q in cfg["quarterly_deadlines"]]


def plan_quarterly(db: DatabaseManager, dl: Downloader, cfg: dict, start: str,
                   markets: tuple[str, ...] = ("TWSE", "TPEX", "UNKNOWN")) -> QuarterlyPlan:
    as_of = dl.as_of
    cal = Calendar(db.get_trading_days("1990-01-01", as_of, as_of=as_of))
    year = int(as_of[:4])
    res = QuarterlyPlan()
    for d in sorted(deadlines(year - 1, cfg) + deadlines(year, cfg), reverse=True):
        usable = cal.next_after(d) if d <= as_of else None
        if usable is not None:
            res.deadline, res.usable_from = d, usable
            break
    if res.usable_from is None:
        return res
    second = (dt.date.fromisoformat(res.usable_from) + dt.timedelta(days=SECOND_PASS_DAYS)).isoformat()
    res.second_pass = second <= as_of
    res.target = second if res.second_pass else res.usable_from
    universe = dl.universe(start, markets)
    for ds in QUARTERLY_DATASETS:
        cov = db.read_sql("SELECT stock_id, MAX(end_date) AS cov_end FROM data_download_log WHERE dataset = ? "
                          "AND status IN ('success','empty') GROUP BY stock_id", (DATASETS[ds][2],))
        cov_end = dict(zip(cov["stock_id"], cov["cov_end"]))
        res.due[ds] = [s for s in universe
                       if (cov_end.get(s) or "") < res.target and dl.plan(ds, s, start, as_of)]
    return res


def run_quarterly(db: DatabaseManager, dl: Downloader, cfg: dict, start: str,
                  dry_run: bool = False) -> tuple[QuarterlyPlan, list[RunSummary]]:
    plan = plan_quarterly(db, dl, cfg, start)
    summaries: list[RunSummary] = []
    if dry_run:
        return plan, summaries
    for ds in QUARTERLY_DATASETS:
        if plan.due.get(ds):
            s = dl.download(ds, plan.due[ds], start)
            summaries.append(s)
            if s.gated:
                break
    return plan, summaries


def format_plan(plan: QuarterlyPlan) -> str:
    if plan.deadline is None:
        return "quarterly statements: no filing deadline with a loaded next trading day; run `download reference`"
    which = "second pass (late filings)" if plan.second_pass else "first pass"
    head = (f"quarterly statements: deadline {plan.deadline}, usable from {plan.usable_from} | {which}: "
            f"stocks covered only before {plan.target} are due")
    if plan.total == 0:
        return head + "\nnothing due"
    return head + "\n" + "  ".join(f"{ds} {len(v)}" for ds, v in plan.due.items()) + f"  (total requests ~{plan.total})"

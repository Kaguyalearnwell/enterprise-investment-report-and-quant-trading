"""v2-3 core rebalancer (historical simulation only; no real orders). docs/v2_3_preregistration.md §3.3-§4.

Each trading day d:
  0. corporate actions on holdings (cash dividends credited; share-count events rescale shares);
  1. OPEN: sells deferred by a locked limit-down retry;
  2. OPEN, only on execution days (the day after a decision date):
       a. sell holdings the selector does not keep (locked limit-down -> retried next day);
       b. trim any holding above max_weight (20%) of equity back to 20%;
       c. buy candidates in order until `max_holdings` (5) are held: target = equity x target_weight (12%)
          x core ladder x account brake; no fill at a limit-up open; whole lots before 2020-10-26 (an unaffordable
          lot passes the slot to the next candidate and is counted); notional >= min_notional; industry <= 25%;
  3. CLOSE: mark to market, delistings, drawdown ladders (core sleeve and the whole account).
There are no price stops: exits happen only at a rebalance (floor failure, rank buffer, pool exit) or delisting.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from backend.backtesting.engine import CASH_EVENTS, SHARE_EVENTS, Bar
from backend.backtesting.execution import is_locked, lot_shares
from backend.v2.execution import V2CostModel
from backend.v2.ladder import Ladder

EPS = 1e-9


@dataclass
class Holding:
    trade_id: int
    stock_id: str
    industry: str | None
    decision_date: str
    entry_date: str
    entry_price: float
    shares: float
    invested: float
    costs: float = 0.0
    dividends: float = 0.0
    realized_trims: float = 0.0
    last_price: float = 0.0
    pending_sell: str | None = None


@dataclass
class CoreResult:
    trades: list[dict] = field(default_factory=list)
    daily: list[dict] = field(default_factory=list)
    counters: dict = field(default_factory=dict)


class CoreRebalancer:
    def __init__(self, cfg: dict, cost: V2CostModel):
        a, c, core = cfg["account"], cfg["costs"], cfg["core"]
        self.cost = cost
        self.initial = float(a["initial_capital"])
        self.max_industry, self.min_notional = a["max_weight_per_industry"], a["min_notional"]
        self.max_holdings, self.target_w, self.max_w = core["max_holdings"], core["target_weight"], core["max_weight"]
        self.budget = cfg["sleeves"]["core"]["budget"]
        self.lots_until, self.board_lot = c["whole_lots_until"], c["board_lot"]
        lad = cfg["drawdown_ladder"]
        mk = lambda h, p, hwm: Ladder(pause_at=p, halve_at=h, recover_below=lad["recover_below"],  # noqa: E731
                                      cooldown=lad["cooldown_bars"], repause_drop=lad["repause_drop"], hwm=hwm)
        self.new_core_ladder = lambda: mk(lad["core"]["halve_at"], lad["core"]["pause_at"], self.initial * self.budget)
        self.new_account_ladder = lambda: mk(None, lad["account_brake"], self.initial)

    def run(self, days: Sequence[str], bars: dict[str, dict[str, Bar]], actions: dict[str, list[dict]],
            meta: dict[str, dict], execution_days: dict[str, str],
            selector: Callable[[str, list[str]], tuple[set, list]],
            market_state: dict[str, str] | None = None) -> CoreResult:
        """execution_days[exec_date] = decision_date; selector(decision_date, holdings) -> (keep, candidates)."""
        res = CoreResult()
        cnt = res.counters
        cash, tid, realized = self.initial, 0, 0.0
        hold: dict[str, Holding] = {}
        core_l, acct_l = self.new_core_ladder(), self.new_account_ladder()
        mstate = market_state or {}
        prev_equity = self.initial

        def bump(k, n=1):
            cnt[k] = cnt.get(k, 0) + n

        def sell(h: Holding, d: str, ref: float, shares: float, reason: str, limit_down=None, full=True):
            nonlocal cash, realized
            odd = shares % self.board_lot != 0
            px = self.cost.fill_price(ref, "sell", odd, limit_down=limit_down)
            value = shares * px
            fee, tax = self.cost.commission(value), self.cost.tax(value)
            cash += value - fee - tax
            h.costs += fee + tax
            if full:
                cost_basis = h.invested * (shares / h.shares) if h.shares else 0.0
                pnl = value - fee - tax - cost_basis + h.dividends + h.realized_trims
                realized += value - fee - tax - cost_basis
                res.trades.append({"trade_id": h.trade_id, "stock_id": h.stock_id, "industry": h.industry,
                                   "decision_date": h.decision_date, "entry_date": h.entry_date,
                                   "entry_price": h.entry_price, "exit_date": d, "exit_price": px,
                                   "exit_reason": reason, "pnl": pnl, "return_pct": pnl / h.invested if h.invested else None,
                                   "costs": h.costs, "dividends": h.dividends, "is_closed": 1})
                del hold[h.stock_id]
            else:                                   # trim: realise the sold part, keep the rest
                part = h.invested * shares / h.shares
                h.realized_trims += value - fee - tax - part
                realized += value - fee - tax - part
                h.invested -= part
                h.shares -= shares
                bump("trims")

        for d in days:
            # 0. corporate actions
            for a in actions.get(d, []):
                h = hold.get(a["stock_id"])
                if h is None or not a.get("before_price") or not a.get("reference_price"):
                    continue
                before, ref = float(a["before_price"]), float(a["reference_price"])
                if a["action_type"] in CASH_EVENTS:
                    div = h.shares * max(before - ref, 0.0)
                    cash += div
                    h.dividends += div
                    realized += div
                elif a["action_type"] in SHARE_EVENTS and ref > 0:
                    h.shares *= before / ref

            # 1. deferred sells
            for sid, h in list(hold.items()):
                if h.pending_sell:
                    b = bars.get(sid, {}).get(d)
                    if b is not None and b.priced and not (is_locked(b.high, b.low, b.limit_down)
                                                           and b.open <= (b.limit_down or 0) + EPS):
                        sell(h, d, b.open, h.shares, h.pending_sell, b.limit_down)

            # 2. rebalance at the open
            if d in execution_days:
                dd = execution_days[d]
                keep, cands = selector(dd, list(hold))
                bump("rebalances")
                for sid, h in list(hold.items()):
                    if sid in keep or h.pending_sell:
                        continue
                    b = bars.get(sid, {}).get(d)
                    if b is None or not b.priced or (is_locked(b.high, b.low, b.limit_down)
                                                     and b.open <= (b.limit_down or 0) + EPS):
                        h.pending_sell = "REBALANCE_OUT"
                        bump("sell_deferred")
                        continue
                    sell(h, d, b.open, h.shares, "REBALANCE_OUT", b.limit_down)
                for sid, h in list(hold.items()):            # trim above the 20% cap
                    b = bars.get(sid, {}).get(d)
                    if h.pending_sell or b is None or not b.priced:
                        continue
                    excess = h.shares * b.open - self.max_w * prev_equity
                    if excess > 0:
                        n = lot_shares(math.ceil(excess / b.open), d, self.lots_until, self.board_lot)
                        if d < self.lots_until and n * b.open < excess:
                            n += self.board_lot                  # whole lots: sell enough to get under the cap
                        n = min(n, h.shares)
                        if n > 0:
                            sell(h, d, b.open, n, "TRIM", b.limit_down, full=n >= h.shares)
                mult = core_l.mult * acct_l.mult
                slots = self.max_holdings - len(hold)
                if slots > 0 and mult == 0:
                    bump("entries_blocked_by_ladder", slots)
                    slots = 0
                for sid in cands:
                    if slots <= 0:
                        break
                    b = bars.get(sid, {}).get(d)
                    if b is None or not b.priced:
                        bump("no_price_on_entry_day")
                        continue
                    if b.limit_up is not None and b.open >= b.limit_up - EPS:
                        bump("limit_up_open")
                        continue
                    target = prev_equity * self.target_w * mult
                    odd_era = d >= self.lots_until
                    fill = self.cost.fill_price(b.open, "buy", False, limit_up=b.limit_up)
                    n = lot_shares(target / fill, d, self.lots_until, self.board_lot)
                    if odd_era and n % self.board_lot:
                        fill = self.cost.fill_price(b.open, "buy", True, limit_up=b.limit_up)
                        n = lot_shares(target / fill, d, self.lots_until, self.board_lot)
                    if n <= 0:
                        bump("whole_lot_unaffordable" if not odd_era else "size_zero")
                        continue
                    value = n * fill
                    if value < self.min_notional - EPS:
                        bump("below_min_notional")
                        continue
                    ind = meta.get(sid, {}).get("industry")
                    ind_val = sum(x.shares * x.last_price for x in hold.values() if ind and x.industry == ind)
                    if ind and ind_val + value > self.max_industry * prev_equity + EPS:
                        bump("industry_cap")
                        continue
                    fee = self.cost.commission(value)
                    if value + fee > cash + 1e-6:
                        bump("insufficient_cash")
                        continue
                    tid += 1
                    cash -= value + fee
                    hold[sid] = Holding(tid, sid, ind, dd, d, fill, float(n), value + fee, costs=fee, last_price=b.open)
                    slots -= 1
                    bump("entries")

            # 3. close
            for sid, h in list(hold.items()):
                b = bars.get(sid, {}).get(d)
                m = meta.get(sid, {})
                if (b is None or not b.priced) and m.get("delisting_date") and d >= m["delisting_date"]:
                    sell(h, d, h.last_price, h.shares, "DELISTED")
                    continue
                if b is not None and b.priced:
                    h.last_price = b.close
            mv = sum(h.shares * h.last_price for h in hold.values())
            equity = cash + mv
            unreal = sum(h.shares * h.last_price - h.invested for h in hold.values())
            core_nav = self.initial * self.budget + realized + unreal
            core_l.update(core_nav, mstate.get(d, "neutral"), d)
            acct_l.update(equity, mstate.get(d, "neutral"), d)
            res.daily.append({"date": d, "equity": equity, "cash": cash, "market_value": mv,
                              "exposure": mv / equity if equity > 0 else 0.0, "n_positions": len(hold),
                              "core_nav": core_nav, "core_ladder": core_l.state, "account_ladder": acct_l.state})
            prev_equity = equity

        for h in list(hold.values()):
            pnl = h.shares * h.last_price - h.invested + h.dividends + h.realized_trims
            res.trades.append({"trade_id": h.trade_id, "stock_id": h.stock_id, "industry": h.industry,
                               "decision_date": h.decision_date, "entry_date": h.entry_date,
                               "entry_price": h.entry_price, "exit_date": None, "exit_price": h.last_price,
                               "exit_reason": "OPEN_AT_END", "pnl": pnl,
                               "return_pct": pnl / h.invested if h.invested else None, "costs": h.costs,
                               "dividends": h.dividends, "is_closed": 0})
        return res

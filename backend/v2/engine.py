"""v2 multi-sleeve portfolio simulator (historical simulation only; no real orders).

Same daily event order and Taiwan execution rules as the legacy engine (backend/backtesting/engine.py,
which is left untouched): corporate actions -> exits at the open -> entries at the open -> intraday
stops -> close (trailing stop, exit decisions for tomorrow, signals for tomorrow).

New in v2 (docs/v2_redesign_plan.md, user decisions 2026-12-03):
  * two sleeves (core, satellite) with their own per-stock cap, risk per trade and budget; a stock is
    held by at most one sleeve; industry, gross-exposure and open-risk caps are account-wide;
  * satellite budget follows the market tilt (TAIEX total-return weekly rule), given per day;
  * minimum position, BOTH conditions, anchored to TOTAL equity: initial risk >= 0.25% of equity and
    notional >= min_notional;
  * slippage max(1 tick, bps), fills capped at the price limits;
  * drawdown ladder per sleeve plus an account-wide hard brake (backend/v2/ladder.py): drawdown from the
    all-time high-water mark (never reset), halve / pause / restart only after a cooldown in a non-bear market;
  * trailing stop optionally activated only after +k R (k = 0: from day one, the legacy behaviour).
Trailing basis is 'adjusted' (user decision C1, carried over).
"""
from __future__ import annotations

import math
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from backend.backtesting.engine import CASH_EVENTS, SHARE_EVENTS, Bar
from backend.backtesting.execution import entry_check, is_locked, lot_shares, stop_fill
from backend.v2.execution import V2CostModel
from backend.v2.ladder import Ladder

EPS = 1e-9
SLEEVES = ("core", "satellite")


@dataclass
class Position:
    trade_id: int
    stock_id: str
    sleeve: str
    engine: str
    industry: str | None
    signal_date: str
    entry_date: str
    entry_price: float
    shares: float
    initial_stop: float
    stop_basis_entry: float
    stop_basis: float
    r_basis: float
    hc_basis: float = -math.inf
    stop_raw: float = 0.0
    entry_shares: float = 0.0
    px_scale: float = 1.0
    bars_held: int = 0
    below_ma: int = 0
    last_price: float = 0.0
    costs: float = 0.0
    dividends: float = 0.0
    invested: float = 0.0
    trail_active: bool = False
    pending_exit: str | None = None
    x: dict = field(default_factory=dict)        # exit parameters of the engine that opened the position


@dataclass
class SleeveState:
    base_capital: float
    ladder: Ladder
    realized: float = 0.0

    @property
    def risk_mult(self) -> float:
        return self.ladder.mult


@dataclass
class V2Result:
    trades: list[dict] = field(default_factory=list)
    daily: list[dict] = field(default_factory=list)
    skipped: dict = field(default_factory=dict)


class V2PortfolioEngine:
    def __init__(self, cfg: dict, cost: V2CostModel):
        self.cfg, self.cost = cfg, cost
        a, x, c = cfg["account"], cfg["exits"], cfg["costs"]
        self.initial = float(a["initial_capital"])
        self.max_gross, self.max_industry = a["max_gross_exposure"], a["max_weight_per_industry"]
        self.max_open_risk = a["max_portfolio_open_risk"]
        self.min_risk_frac, self.min_notional = a["min_risk_fraction_of_equity"], a["min_notional"]
        self.min_risk_vs_target = a["min_risk_vs_target"]
        self.sleeves = {s: cfg["sleeves"][s] for s in SLEEVES}
        self.exits_default = dict(x)
        self.engine_exits = {name: {**x, **e.get("exits", {})} for name, e in cfg.get("engines", {}).items()}
        bar_ma = cfg["bars"]["trend_ma"]
        for name, ex in {"(default)": x, **self.engine_exits}.items():
            # the bars carry ONE trend-exit MA (computed by the loader from bars.trend_ma)
            if ex["trend_exit_ma"] not in (0, bar_ma):
                raise ValueError(f"engine {name}: trend_exit_ma must be 0 or {bar_ma}")
        self.lots_until, self.board_lot = c["whole_lots_until"], c["board_lot"]
        self.lad = cfg["drawdown_ladder"]
        self.rank, self.seed = cfg["backtest"]["signal_rank"], cfg["backtest"]["random_seed"]

    def exits_for(self, engine: str) -> dict:
        """Exit parameters of an engine: [exits] overridden by [engines.<name>.exits]."""
        return self.engine_exits.get(engine, self.exits_default)

    def _ranked(self, pending: list[dict], d: str) -> list[dict]:
        out = []
        for sl in sorted(SLEEVES, key=lambda s: self.sleeves[s]["priority"]):
            group = sorted([s for s in pending if s["sleeve"] == sl], key=lambda s: s["stock_id"])
            if self.rank == "score":
                group = sorted(group, key=lambda s: -float(s.get("score", 0.0)))
            else:
                rng = np.random.default_rng(self.seed + zlib.crc32(f"{d}|{sl}".encode()))
                group = [group[i] for i in rng.permutation(len(group))]
            out += group
        return out

    def run(self, days: Sequence[str], bars: dict[str, dict[str, Bar]], signals: dict[str, list[dict]],
            actions: dict[str, list[dict]], meta: dict[str, dict],
            satellite_budget: dict[str, float] | None = None,
            market_state: dict[str, str] | None = None) -> V2Result:
        """signals[date] -> [{stock_id, sleeve, engine, signal_date, close, atr, score?}] formed at that close;
        satellite_budget[date] -> share of equity (market tilt); missing -> the sleeve's base budget."""
        res = V2Result()
        skipped = res.skipped
        cash, tid = self.initial, 0
        pos: dict[str, Position] = {}
        lad = self.lad

        def ladder(halve_at, pause_at, hwm):
            return Ladder(pause_at=pause_at, halve_at=halve_at, recover_below=lad["recover_below"],
                          cooldown=lad["cooldown_bars"], repause_drop=lad["repause_drop"], hwm=hwm)
        st = {s: SleeveState(self.initial * self.sleeves[s]["budget"],
                             ladder(lad[s]["halve_at"], lad[s]["pause_at"], self.initial * self.sleeves[s]["budget"]))
              for s in SLEEVES}
        account = ladder(None, lad["account_brake"], self.initial)       # hard brake on the whole account
        mstate = market_state or {}
        pending: list[dict] = []
        prev_equity = self.initial

        def bump(k):
            skipped[k] = skipped.get(k, 0) + 1

        def close_trade(p: Position, d: str, ref: float, reason: str, limit_down: float | None = None):
            nonlocal cash
            odd = p.shares % self.board_lot != 0
            px = self.cost.fill_price(ref, "sell", odd, limit_down=limit_down)
            value = p.shares * px
            fee, tax = self.cost.commission(value), self.cost.tax(value)
            cash += value - fee - tax
            p.costs += fee + tax
            pnl = value - fee - tax - p.invested + p.dividends
            st[p.sleeve].realized += pnl
            risk = p.entry_shares * (p.entry_price - p.initial_stop)
            res.trades.append({
                "trade_id": p.trade_id, "stock_id": p.stock_id, "sleeve": p.sleeve, "engine": p.engine,
                "industry": p.industry, "signal_date": p.signal_date, "entry_date": p.entry_date,
                "entry_price": p.entry_price, "initial_stop": p.initial_stop, "shares": p.entry_shares,
                "invested": p.invested, "exit_date": d, "exit_price": px, "exit_reason": reason, "costs": p.costs,
                "dividends": p.dividends, "pnl": pnl, "return_pct": pnl / p.invested if p.invested else None,
                "r_multiple": pnl / risk if risk > 0 else None, "holding_days": p.bars_held, "is_closed": 1})
            del pos[p.stock_id]

        for d in days:
            # 0. corporate actions --------------------------------------------------------------
            for a in actions.get(d, []):
                p = pos.get(a["stock_id"])
                if p is None or not a.get("before_price") or not a.get("reference_price"):
                    continue
                before, ref = float(a["before_price"]), float(a["reference_price"])
                if a["action_type"] in CASH_EVENTS:
                    div = p.shares * max(before - ref, 0.0)
                    cash += div
                    p.dividends += div
                elif a["action_type"] in SHARE_EVENTS and ref > 0:
                    p.shares *= before / ref
                    p.px_scale *= ref / before

            # 1. open: exits decided yesterday -------------------------------------------------------
            for sid, p in list(pos.items()):
                if p.pending_exit is None:
                    continue
                bar = bars[sid].get(d)
                if bar is None or not bar.priced:
                    continue
                if is_locked(bar.high, bar.low, bar.limit_down) and bar.open <= (bar.limit_down or 0) + EPS:
                    bump("exit_deferred_limit_down")
                    continue
                close_trade(p, d, bar.open, p.pending_exit, bar.limit_down)

            # 2. open: entries ---------------------------------------------------------------------
            if pending:
                mv = sum(p.shares * p.last_price for p in pos.values())
                sleeve_mv = {s: sum(p.shares * p.last_price for p in pos.values() if p.sleeve == s) for s in SLEEVES}
                open_risk = sum(p.shares * max(p.entry_price * p.px_scale - p.stop_raw, 0.0) for p in pos.values())
                budgets = {"core": self.sleeves["core"]["budget"],
                           "satellite": (satellite_budget or {}).get(d, self.sleeves["satellite"]["budget"])}
                for s in self._ranked(pending, d):
                    sid, sl = s["stock_id"], s["sleeve"]
                    if sid in pos:
                        bump("already_held")
                        continue
                    if account.mult == 0:
                        bump("account_brake")
                        continue
                    if st[sl].risk_mult == 0:
                        bump(f"sleeve_paused:{sl}")
                        continue
                    bar = bars.get(sid, {}).get(d)
                    if bar is None or not bar.priced:
                        bump("no_price_on_entry_day")
                        continue
                    x = self.exits_for(s.get("engine", sl))
                    why = entry_check(bar.open, bar.limit_up, s["close"], s["atr"], x["max_gap_atr"])
                    if why:
                        bump(why)
                        continue
                    ind = meta.get(sid, {}).get("industry")
                    ind_val = sum(p.shares * p.last_price for p in pos.values() if ind and p.industry == ind)
                    cfg_s = self.sleeves[sl]

                    def size(odd: bool):
                        fill = self.cost.fill_price(bar.open, "buy", odd, limit_up=bar.limit_up)
                        stop = fill - x["stop_atr_mult"] * s["atr"]
                        per = fill - stop
                        if per <= EPS:
                            return fill, stop, 0, "invalid_stop"
                        e = prev_equity
                        caps = {
                            "risk_budget": e * cfg_s["risk_per_trade"] * st[sl].risk_mult * account.mult / per,
                            "max_weight": e * cfg_s["max_weight_per_stock"] / fill,
                            "sleeve_budget": max(e * budgets[sl] - sleeve_mv[sl], 0.0) / fill,
                            "max_industry": max(e * self.max_industry - ind_val, 0.0) / fill,
                            "max_exposure": max(e * self.max_gross - mv, 0.0) / fill,
                            "max_open_risk": max(e * self.max_open_risk - open_risk, 0.0) / per,
                            "cash": max(cash - self.cost.min_commission, 0.0)
                            / (fill * (1 + self.cost.commission_rate * self.cost.commission_discount)),
                        }
                        b = min(caps, key=caps.get)
                        return fill, stop, lot_shares(caps[b], d, self.lots_until, self.board_lot), b

                    fill, stop, shares, binding = size(False)
                    if d >= self.lots_until and shares % self.board_lot:
                        fill, stop, shares, binding = size(True)
                    if shares <= 0:
                        bump(f"size_zero:{binding}")
                        continue
                    # minimum risk anchored to TOTAL equity, but never above 80% of today's target risk:
                    # otherwise a reduced target (drawdown ladder) rounded down to whole shares could
                    # fall below the floor on every entry and freeze the sleeve for good
                    target = prev_equity * cfg_s["risk_per_trade"] * st[sl].risk_mult * account.mult
                    min_risk = min(self.min_risk_frac * prev_equity, self.min_risk_vs_target * target)
                    if shares * (fill - stop) < min_risk - EPS:
                        bump(f"below_min_risk:{binding}")
                        continue
                    if shares * fill < self.min_notional - EPS:
                        bump(f"below_min_notional:{binding}")
                        continue
                    value = shares * fill
                    fee = self.cost.commission(value)
                    if value + fee > cash + 1e-6:
                        bump("insufficient_cash")
                        continue
                    tid += 1
                    cash -= value + fee
                    e_b, s_b = fill * bar.pf, stop * bar.pf
                    pos[sid] = Position(tid, sid, sl, s.get("engine", sl), ind, s["signal_date"], d, fill, float(shares),
                                        stop, e_b, s_b, e_b - s_b, last_price=bar.open, stop_raw=stop, costs=fee,
                                        invested=value + fee, entry_shares=float(shares),
                                        trail_active=x["trail_activation_r"] <= 0, x=x)
                    mv += value
                    sleeve_mv[sl] += value
                    open_risk += shares * (fill - stop)
                    bump(f"filled:{sl}:{binding}")
            pending = []

            # 3. intraday stops ------------------------------------------------------------------------
            for sid, p in list(pos.items()):
                bar = bars[sid].get(d)
                if bar is None or not bar.priced:
                    continue
                hit = stop_fill(bar.open, bar.high, bar.low, p.stop_basis / bar.pf, bar.limit_down)
                if hit is None:
                    continue
                kind, ref = hit
                reason = "STOP_INITIAL" if p.stop_basis <= (p.stop_basis_entry - p.r_basis) + EPS else "STOP_TRAIL"
                if kind == "locked":
                    p.pending_exit = reason + "_DEFERRED"
                    bump("stop_locked_limit_down")
                    continue
                close_trade(p, d, ref, reason + ("_GAP" if kind == "gap" else ""), bar.limit_down)

            # 4. close -------------------------------------------------------------------------------------
            for sid, p in list(pos.items()):
                bar = bars[sid].get(d)
                m = meta.get(sid, {})
                if (bar is None or not bar.priced) and m.get("delisting_date") and d >= m["delisting_date"]:
                    close_trade(p, d, p.last_price, "DELISTED")
                    continue
                if bar is None or not bar.priced:
                    continue
                p.last_price = bar.close
                p.bars_held += 1
                c_b = bar.close * bar.pf
                p.hc_basis = max(p.hc_basis, c_b)
                x = p.x
                if not p.trail_active and p.hc_basis >= p.stop_basis_entry + x["trail_activation_r"] * p.r_basis - EPS:
                    p.trail_active = True
                atr_b = bar.atr_raw * bar.pf if not math.isnan(bar.atr_raw) else math.nan
                if p.trail_active and not math.isnan(atr_b):
                    p.stop_basis = max(p.stop_basis, p.hc_basis - x["trail_atr_mult"] * atr_b)
                p.stop_raw = p.stop_basis / bar.pf
                if x["trend_exit_ma"]:
                    below = not math.isnan(bar.ma34_adj) and bar.adj_close < bar.ma34_adj
                    p.below_ma = p.below_ma + 1 if below else 0
                if p.pending_exit is None:
                    if x["trend_exit_ma"] and p.below_ma >= x["trend_exit_bars"]:
                        p.pending_exit = f"TREND_MA{x['trend_exit_ma']}"
                    elif p.bars_held >= x["time_stop_bars"] and \
                            p.hc_basis < p.stop_basis_entry + x["time_stop_min_r"] * p.r_basis:
                        p.pending_exit = "TIME_STOP"
            pending = [s for s in signals.get(d, []) if s["stock_id"] not in pos]

            # mark to market, sleeve NAV and drawdown ladder -------------------------------------------------
            mv = sum(p.shares * p.last_price for p in pos.values())
            equity = cash + mv
            row = {"date": d, "equity": equity, "cash": cash, "market_value": mv,
                   "exposure": mv / equity if equity > 0 else 0.0, "n_positions": len(pos),
                   "satellite_budget": (satellite_budget or {}).get(d, self.sleeves["satellite"]["budget"])}
            for sl, s in st.items():
                unreal = sum(p.shares * p.last_price - p.invested + p.dividends for p in pos.values() if p.sleeve == sl)
                nav = s.base_capital + s.realized + unreal
                s.ladder.update(nav, mstate.get(d, "neutral"), d)
                row[f"{sl}_nav"] = nav
                row[f"{sl}_mv"] = sum(p.shares * p.last_price for p in pos.values() if p.sleeve == sl)
                row[f"{sl}_drawdown"] = s.ladder.drawdown(nav)
                row[f"{sl}_risk_mult"] = s.risk_mult
                row[f"{sl}_ladder"] = s.ladder.state
            account.update(equity, mstate.get(d, "neutral"), d)
            row["account_drawdown"], row["account_ladder"] = account.drawdown(equity), account.state
            res.daily.append(row)
            prev_equity = equity

        for p in list(pos.values()):             # open at the end: marked to market, not a real exit
            pnl = p.shares * p.last_price - p.invested + p.dividends
            risk = p.entry_shares * (p.entry_price - p.initial_stop)
            res.trades.append({
                "trade_id": p.trade_id, "stock_id": p.stock_id, "sleeve": p.sleeve, "engine": p.engine,
                "industry": p.industry, "signal_date": p.signal_date, "entry_date": p.entry_date,
                "entry_price": p.entry_price, "initial_stop": p.initial_stop, "shares": p.entry_shares,
                "invested": p.invested, "exit_date": None, "exit_price": p.last_price, "exit_reason": "OPEN_AT_END",
                "costs": p.costs, "dividends": p.dividends, "pnl": pnl,
                "return_pct": pnl / p.invested if p.invested else None,
                "r_multiple": pnl / risk if risk > 0 else None, "holding_days": p.bars_held, "is_closed": 0})
        return res

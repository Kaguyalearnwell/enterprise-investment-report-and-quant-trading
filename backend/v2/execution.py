"""v2 execution costs: slippage = max(1 tick, bps) per side, fills capped at the day's price limits.

Raw (unadjusted) prices only. Commission and tax follow the legacy CostModel definitions.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from backend.data.normalizers.price_limits import tick_size

EPS = 1e-9


def tick_up(price: float) -> float:
    """One tick above `price`, after aligning an off-grid price UP to the grid (buy side is adverse up).
    E.g. 50.03 -> aligned 50.1 -> 50.2; an on-grid 50.0 -> 50.1."""
    p = Decimal(str(_round(price, "buy")))
    return float(p + tick_size(p))


def tick_down(price: float) -> float:
    """One tick below `price`, after aligning an off-grid price DOWN to the grid (sell side is adverse down).
    Uses the tick of the band just below: 50.0 -> 49.95; 47.537 -> aligned 47.50 -> 47.45."""
    p = Decimal(str(_round(price, "sell")))
    t = tick_size(p - Decimal("0.000001"))
    return float(p - t)


def _round(x: float, side: str) -> float:
    d = Decimal(str(x))
    t = tick_size(d)
    mode = ROUND_CEILING if side == "buy" else ROUND_FLOOR
    return float((d / t).to_integral_value(rounding=mode) * t)


@dataclass(frozen=True)
class V2CostModel:
    commission_rate: float = 0.001425
    commission_discount: float = 0.6
    min_commission: float = 20.0
    sell_tax_rate: float = 0.003
    slippage_bps: float = 20.0
    odd_lot_extra_bps: float = 10.0

    def commission(self, value: float) -> float:
        if value <= 0:
            return 0.0
        return max(self.min_commission, value * self.commission_rate * self.commission_discount)

    def tax(self, value: float) -> float:
        return value * self.sell_tax_rate

    def fill_price(self, reference: float, side: str, odd_lot: bool = False,
                   limit_up: float | None = None, limit_down: float | None = None) -> float:
        """Buy: max(reference x (1 + bps) rounded up, reference + 1 tick); sell symmetric.
        A fill never crosses the day's limit price (no trade is possible beyond it)."""
        bps = self.slippage_bps + (self.odd_lot_extra_bps if odd_lot else 0.0)
        if side == "buy":
            px = max(_round(reference * (1 + bps / 1e4), "buy"), tick_up(reference))
            return min(px, limit_up) if limit_up is not None else px
        px = min(_round(reference * (1 - bps / 1e4), "sell"), tick_down(reference))
        return max(px, limit_down) if limit_down is not None else px


def cost_model(cfg: dict, scenario: str = "base") -> V2CostModel:
    c, s = cfg["costs"], cfg["costs"][scenario]
    return V2CostModel(commission_rate=c["commission_rate"], commission_discount=s["commission_discount"],
                       min_commission=c["min_commission"], sell_tax_rate=c["sell_tax_rate"],
                       slippage_bps=float(s["slippage_bps"]), odd_lot_extra_bps=c["odd_lot_extra_slippage_bps"])

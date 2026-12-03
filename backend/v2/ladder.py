"""Drawdown ladder (v2 amendment, user decision 2026-12-03, option B). Pure state machine, one per sleeve
plus one for the whole account.

Drawdown is always measured from the ALL-TIME high-water mark (HWM) of the NAV; the HWM is never reset
downwards (the v2-1 proxy reset it after each pause, which let a sleeve lose 12% again and again in 2022).

States and new-position multiplier:
  normal  1.0   drawdown < halve_at
  half    0.5   halve_at <= drawdown < pause_at; back to normal when drawdown < recover_below (hysteresis)
  paused  0.0   drawdown >= pause_at; leaves only when BOTH the cooldown has elapsed AND the market tilt state
                (TAIEX total-return weekly rule) is not "bear" -> restart
  restart 0.5   back to normal only at a NEW all-time high; paused again if the NAV falls `repause_drop`
                below the NAV on the restart day (the HWM is still the old one)
halve_at = None disables the half state (used for the account-wide hard brake).
"""
from __future__ import annotations

from dataclasses import dataclass, field

EPS = 1e-12


@dataclass
class Ladder:
    pause_at: float
    halve_at: float | None = None
    recover_below: float = 0.08
    cooldown: int = 20
    repause_drop: float = 0.05
    hwm: float = 0.0
    state: str = "normal"
    cool_left: int = 0
    restart_nav: float = 0.0
    log: list = field(default_factory=list)

    @property
    def mult(self) -> float:
        return {"normal": 1.0, "half": 0.5, "paused": 0.0, "restart": 0.5}[self.state]

    def drawdown(self, nav: float) -> float:
        return 1 - nav / self.hwm if self.hwm > 0 else 0.0

    def _pause(self, date):
        self.state, self.cool_left = "paused", self.cooldown
        self.log.append((date, "paused"))

    def update(self, nav: float, market_state: str = "neutral", date: str | None = None) -> float:
        """Call once per day after the close; returns the multiplier for the NEXT day's new positions."""
        new_high = nav >= self.hwm - EPS
        self.hwm = max(self.hwm, nav)
        dd = self.drawdown(nav)
        s = self.state
        if s == "paused":
            self.cool_left = max(self.cool_left - 1, 0)
            if self.cool_left == 0 and market_state != "bear":
                self.state, self.restart_nav = "restart", nav
                self.log.append((date, "restart"))
        elif s == "restart":
            if new_high:
                self.state = "normal"
            elif nav <= self.restart_nav * (1 - self.repause_drop) + EPS:
                self._pause(date)
        else:
            if dd >= self.pause_at - EPS:
                self._pause(date)
            elif s == "normal" and self.halve_at is not None and dd >= self.halve_at - EPS:
                self.state = "half"
            elif s == "half" and dd < self.recover_below:
                self.state = "normal"
        return self.mult

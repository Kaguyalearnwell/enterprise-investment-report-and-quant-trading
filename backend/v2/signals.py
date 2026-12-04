"""v2 signal interface: an engine is at most 3 named conditions combined with AND.

Entry events are separated at the source:
  1. state  = AND of the engine's conditions (no eligibility involved);
  2. edge   = state is True today and was False on the previous bar (rising edge of the conditions);
  3. entry  = edge AND eligible today.
An eligibility flicker (e.g. turnover crossing the liquidity threshold) can therefore never create a
second entry while the conditions stay true; conversely an edge that happens on an ineligible day is
dropped, not deferred. (The legacy fib_bb_weekly/2 took the edge of state AND eligible.)
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

MAX_CONDITIONS = 3


@dataclass(frozen=True)
class EngineSpec:
    name: str
    sleeve: str                 # "core" | "satellite"
    conditions: tuple[str, ...]

    def __post_init__(self):
        if not 1 <= len(self.conditions) <= MAX_CONDITIONS:
            raise ValueError(f"{self.name}: an engine uses 1-{MAX_CONDITIONS} conditions, got {len(self.conditions)}")
        if len(set(self.conditions)) != len(self.conditions):
            raise ValueError(f"{self.name}: duplicated condition")
        if self.sleeve not in ("core", "satellite"):
            raise ValueError(f"{self.name}: sleeve must be core or satellite")


def condition_state(features: pd.DataFrame, spec: EngineSpec) -> pd.Series:
    missing = [c for c in spec.conditions if c not in features]
    if missing:
        raise KeyError(f"{spec.name}: missing condition columns {missing}")
    st = pd.Series(True, index=features.index)
    for c in spec.conditions:
        st &= features[c].fillna(False).astype(bool)
    return st


def entry_events(state: pd.Series, eligible: pd.Series) -> pd.Series:
    """Rising edge of the conditions, then masked by eligibility (one stock, one time-ordered index)."""
    state = state.fillna(False).astype(bool)
    edge = state & ~state.shift(1, fill_value=False)
    return edge & eligible.reindex(state.index).fillna(False).astype(bool)

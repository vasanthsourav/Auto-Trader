
# ============================================================
# 中文名称: GTJA #18 - 条件量价强度
# 简要说明: RANK(DELTA(VWAP, 1))^3 / RANK(CORR(LOW, MEAN(VOLUME,50), 12))，VWAP一阶变化与量价相关性的比率。
# 典型用途: 用于识别VWAP加速变化时的交易机会。
# ============================================================
"""GTJA Alpha #18.

Formula: CLOSE/DELAY(CLOSE,5)
Source: 国泰君安 191 alpha 研报 (2014), alpha 18."""

from __future__ import annotations

import pandas as pd

from app.alpha_zoo.base import (
    safe_div,
)

__alpha_meta__ = {
    "id": "gtja191_018",
    "theme": ['momentum'],
    "formula_latex": 'CLOSE/DELAY(CLOSE,5)',
    "columns_required": ['close'],
    "extras_required": [],
    "requires_sector": False,
    "universe": ["equity_cn"],
    "frequency": ["1d"],
    "decay_horizon": 5,
    "min_warmup_bars": 6,
    "notes": '5d price ratio.',
}

def compute(panel: dict) -> pd.DataFrame:
    c = panel["close"]
    return safe_div(c, c.shift(5))

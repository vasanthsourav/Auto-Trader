
# ============================================================
# 中文名称: GTJA Alpha #97
# 简要说明: 国泰君安191短周期交易型alpha因子第97号，详见公式定义。
# 典型用途: 在A股市场经中性化处理后用于选股或股指期货日内交易。
# ============================================================
"""GTJA Alpha #97.

Formula: STD(VOLUME,10)
Source: 国泰君安 191 alpha 研报 (2014), alpha 97."""

from __future__ import annotations

import pandas as pd

from app.alpha_zoo.base import (
    ts_std,
)

__alpha_meta__ = {
    "id": "gtja191_097",
    "theme": ['volatility', 'volume'],
    "formula_latex": 'STD(VOLUME,10)',
    "columns_required": ['volume'],
    "extras_required": [],
    "requires_sector": False,
    "universe": ["equity_cn"],
    "frequency": ["1d"],
    "decay_horizon": 10,
    "min_warmup_bars": 11,
    "notes": '10d std of volume.',
}

def compute(panel: dict) -> pd.DataFrame:
    return ts_std(panel["volume"], 10)

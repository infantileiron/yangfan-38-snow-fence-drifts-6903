"""米制与英制（英尺轮）单位归一。

坐标统一换算成米，雪深读数统一换算成厘米。所有换算函数都是纯函数，
不接触全局状态；英制按 1 英尺 = 0.3048 米、1 英寸 = 0.0254 米的国际定义换算。
"""

from __future__ import annotations

import math

# 国际码磅协议定义的精确换算系数。
FOOT_TO_METER = 0.3048
INCH_TO_METER = 0.0254
# 英制雪深以英寸读入，厘米换算在米的基础上放大 100 倍。
INCH_TO_CENTIMETER = INCH_TO_METER * 100.0

_METRIC_UNITS = frozenset({"m", "meter", "meters", "metre", "metres", "米", "米制"})
_IMPERIAL_UNITS = frozenset({"ft", "foot", "feet", "in", "inch", "inches", "英尺", "英寸", "英制"})


def _finite(value: float, label: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label}必须是有限数值。")
    return number


def to_meters(value, unit: str) -> float:
    """把坐标长度按给定单位换算成米。"""
    number = _finite(value, "坐标")
    if number < 0:
        raise ValueError("坐标不能为负值。")
    key = (unit or "").strip().lower()
    if key in _METRIC_UNITS:
        return number
    if key in _IMPERIAL_UNITS:
        # 英尺轮队的坐标以英尺登记（沿栅 / 下风向距离）。
        return number * FOOT_TO_METER
    raise ValueError(f"不支持的坐标单位：{unit!r}。")


def to_centimeters(value, unit: str) -> float:
    """把雪深读数按给定单位换算成厘米。"""
    number = _finite(value, "雪深")
    if number < 0:
        raise ValueError("雪深不能为负值。")
    key = (unit or "").strip().lower()
    if key in _METRIC_UNITS:
        # 米制雪深以厘米登记。
        return number
    if key in _IMPERIAL_UNITS:
        # 英尺轮队的雪深以英寸读入。
        return number * INCH_TO_CENTIMETER
    raise ValueError(f"不支持的雪深单位：{unit!r}。")


def round_trip_guard(tolerance_cm: float) -> float:
    """容差合法性校验，集中一处避免各调用点重复判断。"""
    tolerance = _finite(tolerance_cm, "归并容差")
    if tolerance <= 0:
        raise ValueError("归并容差必须为正数。")
    return tolerance

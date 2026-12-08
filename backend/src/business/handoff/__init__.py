"""测绳队分段交接的同轮证据合单域。

两支测绳队（米制 / 英尺轮）分段提交同一轮风雪后的走线记录，本域负责：

* 把不同单位的坐标与读数归一到米 / 厘米；
* 在 2 cm 容差内归并同桩位，保留每一条原始读数，不做数据丢失；
* 按深雪线做保守并集判定，避免漏掉埋人的深雪点；
* 合成同轮证据、导出保留原始读数的交接单；
* 以只追加账本维护原签发记录与补充单，重复送达 / 重试幂等。

模块只依赖 Python 标准库，便于脱离数据库与网络单独验证，
并满足 4800 条混合测点在 512 MB 内存、15 秒内完成一次合单的约束。
"""

from .export import render_handoff_csv
from .ledger import HandoffLedger, LedgerError
from .merge import (
    METRIC,
    IMPERIAL,
    SOURCE_TEAMS,
    merge_round,
    MergeError,
)
from .units import to_centimeters, to_meters

__all__ = [
    "HandoffLedger",
    "LedgerError",
    "merge_round",
    "MergeError",
    "METRIC",
    "IMPERIAL",
    "SOURCE_TEAMS",
    "render_handoff_csv",
    "to_centimeters",
    "to_meters",
]

"""同轮证据合单引擎。

输入两支测绳队分段送达的原始记录（普通 dict，JSON 友好），输出一份同轮证据包：

* 坐标 / 雪深先归一到米 / 厘米，原始读数原样保留；
* 同桩位优先按 ``stake_id`` 归并，无桩号记录在 ``tolerance_cm`` 容差内按空间归并；
* 深雪判定取各来源的保守并集，并对深雪线下方一个守卫带内的临线点单独标注；
* 空白样带不丢弃，按来源并集后仍缺实测的点保留为空白证据；
* 全程维护“原始读数零丢失”不变量，并以网格哈希把归并控制在线性时间。

引擎本身是纯函数、确定性输出；重复送达 / 重试的幂等由 :mod:`ledger` 负责。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .units import round_trip_guard, to_centimeters, to_meters

METRIC = "metric"
IMPERIAL = "imperial"
SOURCE_TEAMS = (METRIC, IMPERIAL)
_TEAM_ALIASES = {
    METRIC: METRIC, "米制": METRIC, "metric": METRIC, "m": METRIC,
    IMPERIAL: IMPERIAL, "英制": IMPERIAL, "imperial": IMPERIAL, "ft": IMPERIAL,
}

# 分流结论（中文，与既有业务用语保持一致）。
DEEP_SNOW = "深雪点"
NEAR_LINE = "临线复核"
BLANK_BAND = "空白样带"
NORMAL = "常规点"

DUAL_SOURCE = "dual_source"
SINGLE_METRIC = "single_source:metric"
SINGLE_IMPERIAL = "single_source:imperial"
BLANK_ONLY = "blank_only"

DEFAULT_TOLERANCE_CM = 2.0
DEFAULT_GUARD_BAND_CM = 2.0


class MergeError(ValueError):
    """输入口径不成立或同轮数据自相矛盾时抛出。"""


@dataclass
class Reading:
    """一条归一后的原始读数，原始值与单位始终保留。"""

    reading_id: str
    idem_key: str
    team: str
    survey_round: str
    transect: str
    segment: str
    arrival: int
    stake_id: str | None
    along_m: float
    downwind_m: float
    depth_cm: float | None
    raw: dict = field(repr=False)


@dataclass
class Cluster:
    """一个桩位证据，可能由两支队伍的多条读数共同支撑。

    坐标与深度的统计量在 :meth:`add` 时增量维护，保证中心、跨度、深度极差
    都是 O(1) 读取，避免同簇读数很多时反复求和退化成 O(n²)。
    """

    evidence_id: str
    transect: str
    stake_id: str | None
    readings: list[Reading] = field(default_factory=list)
    _along_sum: float = 0.0
    _down_sum: float = 0.0
    _along_min: float | None = None
    _along_max: float | None = None
    _down_min: float | None = None
    _down_max: float | None = None
    _depth_min: float | None = None
    _depth_max: float | None = None
    _teams_with_depth: set = field(default_factory=set)

    def add(self, reading: Reading) -> None:
        self.readings.append(reading)
        self._along_sum += reading.along_m
        self._down_sum += reading.downwind_m
        self._along_min = reading.along_m if self._along_min is None else min(self._along_min, reading.along_m)
        self._along_max = reading.along_m if self._along_max is None else max(self._along_max, reading.along_m)
        self._down_min = reading.downwind_m if self._down_min is None else min(self._down_min, reading.downwind_m)
        self._down_max = reading.downwind_m if self._down_max is None else max(self._down_max, reading.downwind_m)
        if reading.depth_cm is not None:
            self._teams_with_depth.add(reading.team)
            self._depth_min = reading.depth_cm if self._depth_min is None else min(self._depth_min, reading.depth_cm)
            self._depth_max = reading.depth_cm if self._depth_max is None else max(self._depth_max, reading.depth_cm)

    @property
    def teams_with_depth(self) -> set[str]:
        return self._teams_with_depth

    @property
    def depths(self) -> list[float]:
        return [r.depth_cm for r in self.readings if r.depth_cm is not None]

    @property
    def center(self) -> tuple[float, float]:
        count = len(self.readings)
        return self._along_sum / count, self._down_sum / count

    @property
    def position_spread_m(self) -> float:
        if len(self.readings) == 1:
            return 0.0
        return math.hypot(self._along_max - self._along_min, self._down_max - self._down_min)

    @property
    def depth_spread_cm(self) -> float:
        if self._depth_min is None or self._depth_max is None:
            return 0.0
        return self._depth_max - self._depth_min


def _team(value) -> str:
    try:
        return _TEAM_ALIASES[str(value).strip().lower()]
    except KeyError as exc:
        raise MergeError(f"未知来源队伍：{value!r}，仅支持米制 / 英制。") from exc


def _require(record: dict, key: str, reading_id: str):
    if key not in record or record[key] in (None, ""):
        raise MergeError(f"记录 {reading_id} 缺少必填字段「{key}」。")
    return record[key]


def normalize(record: dict, arrival: int) -> Reading:
    reading_id = str(_require(record, "reading_id", record.get("reading_id", "<未知>")))
    team = _team(_require(record, "team", reading_id))
    survey_round = str(_require(record, "survey_round", reading_id))
    transect = str(_require(record, "transect", reading_id))
    coord_unit = str(_require(record, "coord_unit", reading_id))
    along = to_meters(_require(record, "along", reading_id), coord_unit)
    downwind = to_meters(_require(record, "downwind", reading_id), coord_unit)

    depth = record.get("depth")
    depth_cm = None
    if depth is not None and depth != "":
        depth_unit = record.get("depth_unit") or coord_unit
        depth_cm = to_centimeters(depth, depth_unit)

    stake_id = record.get("stake_id")
    return Reading(
        reading_id=reading_id,
        idem_key=str(record.get("idem_key") or reading_id),
        team=team,
        survey_round=survey_round,
        transect=transect,
        segment=str(record.get("segment") or ""),
        arrival=arrival,
        stake_id=str(stake_id) if stake_id else None,
        along_m=along,
        downwind_m=downwind,
        depth_cm=depth_cm,
        raw=dict(record),
    )


def _grid_key(transect: str, along_m: float, downwind_m: float, cell: float) -> tuple:
    return transect, math.floor(along_m / cell), math.floor(downwind_m / cell)


def _classify(cluster: Cluster, line_cm: float, guard_band_cm: float) -> tuple[str, bool, bool]:
    depths = cluster.depths
    if not depths:
        return BLANK_BAND, False, False
    # 保守并集：任一来源达到深雪线即判深雪，避免漏掉埋人点。
    if max(depths) >= line_cm:
        return DEEP_SNOW, True, False
    # 临线守卫带：略低于深雪线的点也要复核，不能静默放成常规点。
    if max(depths) >= line_cm - guard_band_cm:
        return NEAR_LINE, False, True
    return NORMAL, False, False


def _coverage(cluster: Cluster) -> str:
    teams = cluster.teams_with_depth
    if teams == {METRIC, IMPERIAL}:
        return DUAL_SOURCE
    if teams == {METRIC}:
        return SINGLE_METRIC
    if teams == {IMPERIAL}:
        return SINGLE_IMPERIAL
    return BLANK_ONLY


def merge_round(
    records,
    *,
    survey_round: str,
    deep_snow_line_cm: float,
    tolerance_cm: float = DEFAULT_TOLERANCE_CM,
    guard_band_cm: float = DEFAULT_GUARD_BAND_CM,
):
    """把同轮混合测点合成为一份证据包。

    ``records`` 为原始 dict 列表，顺序即送达顺序（先到 / 后到）。
    深雪线、容差、守卫带单位均为厘米。
    """
    if not records:
        raise MergeError("合单至少需要一条记录。")
    tolerance = round_trip_guard(tolerance_cm)
    if guard_band_cm < 0:
        raise MergeError("临线守卫带不能为负。")
    if deep_snow_line_cm <= 0:
        raise MergeError("深雪线必须为正数。")
    cell = tolerance / 100.0  # 容差厘米转米，作为网格边长。

    readings: list[Reading] = []
    seen_ids: set[str] = set()
    for arrival, record in enumerate(records):
        reading = normalize(record, arrival)
        if reading.survey_round != survey_round:
            raise MergeError(
                f"记录 {reading.reading_id} 属于轮次 {reading.survey_round}，"
                f"与合单轮次 {survey_round} 不一致。请按轮次分别合单。"
            )
        if reading.reading_id in seen_ids:
            raise MergeError(f"记录编号 {reading.reading_id} 在同一批内重复。")
        seen_ids.add(reading.reading_id)
        readings.append(reading)

    clusters: list[Cluster] = []
    by_stake: dict[str, Cluster] = {}
    by_auto: dict[tuple, Cluster] = {}
    # 网格保存各样线附近的证据簇，邻域 3×3 即可覆盖容差边界。
    grid: dict[tuple, list[Cluster]] = {}

    def nearest(transect, along_m, downwind_m):
        best = None
        best_distance = None
        base_ax = math.floor(along_m / cell)
        base_dy = math.floor(downwind_m / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for candidate in grid.get((transect, base_ax + dx, base_dy + dy), ()):
                    cx, cy = candidate.center
                    distance = math.hypot(along_m - cx, downwind_m - cy)
                    if distance <= cell and (best_distance is None or distance < best_distance):
                        best, best_distance = candidate, distance
        return best

    auto_seq: dict[str, int] = {}
    for reading in readings:
        cluster = None
        if reading.stake_id is not None:
            cluster = by_stake.get(reading.stake_id)
            if cluster is None:
                # 桩号可能与既有无桩号证据在容差内重合（交界桩位与已签点重合）。
                neighbor = nearest(reading.transect, reading.along_m, reading.downwind_m)
                if neighbor is not None and neighbor.stake_id is None:
                    cluster = neighbor
                    cluster.stake_id = reading.stake_id
                    by_stake[reading.stake_id] = cluster
                else:
                    cluster = Cluster(evidence_id=f"EV-{reading.stake_id}", transect=reading.transect,
                                      stake_id=reading.stake_id)
                    clusters.append(cluster)
                    by_stake[reading.stake_id] = cluster
        else:
            neighbor = nearest(reading.transect, reading.along_m, reading.downwind_m)
            if neighbor is not None:
                cluster = neighbor
            else:
                auto_seq[reading.transect] = auto_seq.get(reading.transect, 0) + 1
                evidence_id = f"EV-{reading.transect}-A{auto_seq[reading.transect]:04d}"
                cluster = Cluster(evidence_id=evidence_id, transect=reading.transect, stake_id=None)
                clusters.append(cluster)
                by_auto[(reading.transect, auto_seq[reading.transect])] = cluster
        cluster.add(reading)
        # 新增读数后中心会移动，把证据簇登记到其覆盖到的网格单元。
        cx, cy = cluster.center
        for gx in (math.floor(cx / cell) - 1, math.floor(cx / cell), math.floor(cx / cell) + 1):
            for gy in (math.floor(cy / cell) - 1, math.floor(cy / cell), math.floor(cy / cell) + 1):
                bucket = grid.setdefault((cluster.transect, gx, gy), [])
                if cluster not in bucket:
                    bucket.append(cluster)

    merged = []
    transect_coverage: dict[str, dict] = {}
    for cluster in sorted(clusters, key=lambda c: (c.transect, c.center[0], c.center[1], c.evidence_id)):
        along, downwind = cluster.center
        classification, deep_snow, near_line = _classify(cluster, deep_snow_line_cm, guard_band_cm)
        coverage = _coverage(cluster)
        position_conflict = cluster.position_spread_m > cell
        tolerance_ok = cluster.depth_spread_cm <= tolerance
        item = {
            "evidence_id": cluster.evidence_id,
            "stake_id": cluster.stake_id,
            "transect": cluster.transect,
            "along_fence_m": round(along, 6),
            "downwind_m": round(downwind, 6),
            "position_spread_m": round(cluster.position_spread_m, 6),
            "depth_spread_cm": round(cluster.depth_spread_cm, 6),
            "within_tolerance": tolerance_ok,
            "position_conflict": position_conflict,
            "coverage": coverage,
            "classification": classification,
            "deep_snow": deep_snow,
            "near_line": near_line,
            "source_count": len(cluster.teams_with_depth),
            "reading_count": len(cluster.readings),
            "readings": [
                {
                    "reading_id": r.reading_id,
                    "idem_key": r.idem_key,
                    "team": r.team,
                    "segment": r.segment,
                    "arrival": r.arrival,
                    "stake_id": r.stake_id,
                    "along_fence_m": round(r.along_m, 6),
                    "downwind_m": round(r.downwind_m, 6),
                    "depth_cm": None if r.depth_cm is None else round(r.depth_cm, 6),
                    "raw": r.raw,
                }
                for r in sorted(cluster.readings, key=lambda r: r.arrival)
            ],
        }
        merged.append(item)
        stats = transect_coverage.setdefault(cluster.transect, {
            "transect": cluster.transect, "metric_points": 0, "imperial_points": 0,
            "dual_points": 0, "blank_bands": 0,
        })
        if coverage == DUAL_SOURCE:
            stats["dual_points"] += 1
        if METRIC in cluster.teams_with_depth:
            stats["metric_points"] += 1
        if IMPERIAL in cluster.teams_with_depth:
            stats["imperial_points"] += 1
        if classification == BLANK_BAND:
            stats["blank_bands"] += 1

    for stats in transect_coverage.values():
        if stats["metric_points"] and stats["imperial_points"]:
            stats["coverage"] = "dual_covered"
        elif stats["metric_points"]:
            stats["coverage"] = "metric_only"
        elif stats["imperial_points"]:
            stats["coverage"] = "imperial_only"
        else:
            stats["coverage"] = "blank_only"

    total_readings = len(readings)
    preserved = sum(item["reading_count"] for item in merged)
    # 零丢失不变量：合单前后原始读数条数必须严格相等。
    if preserved != total_readings:
        raise MergeError(f"合单丢失读数：输入 {total_readings} 条，仅保留 {preserved} 条。")

    counts = {
        "input_readings": total_readings,
        "evidence_clusters": len(merged),
        "dual_source": sum(i["coverage"] == DUAL_SOURCE for i in merged),
        "single_source": sum(i["coverage"] in (SINGLE_METRIC, SINGLE_IMPERIAL) for i in merged),
        "blank_bands": sum(i["classification"] == BLANK_BAND for i in merged),
        "deep_snow": sum(i["deep_snow"] for i in merged),
        "near_line": sum(i["near_line"] for i in merged),
        "tolerance_breaches": sum(not i["within_tolerance"] for i in merged),
        "position_conflicts": sum(i["position_conflict"] for i in merged),
        "preserved_readings": preserved,
        "lost_readings": total_readings - preserved,
    }
    return {
        "survey_round": survey_round,
        "deep_snow_line_cm": float(deep_snow_line_cm),
        "tolerance_cm": float(tolerance),
        "guard_band_cm": float(guard_band_cm),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "transect_coverage": sorted(transect_coverage.values(), key=lambda s: s["transect"]),
        "clusters": merged,
    }

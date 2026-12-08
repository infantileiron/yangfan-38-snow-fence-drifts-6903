"""4800 条混合测点的合单性能基准。

校验需求约束：一次合单计算在 15 秒内完成、进程峰值内存不超过 512 MB，
并复核合单前后原始读数零丢失。用标准库实现，可离线运行：

    python3 -m scripts.bench_handoff
"""

from __future__ import annotations

import gc
import json
import resource
import time
import tracemalloc

from src.business.handoff import HandoffLedger, merge_round
from src.business.handoff.units import FOOT_TO_METER, INCH_TO_CENTIMETER

SURVEY_ROUND = "R-BENCH"
DEEP_SNOW_LINE_CM = 57.0
TOTAL_READINGS = 4800
TIME_BUDGET_SECONDS = 15.0
MEMORY_BUDGET_MB = 512.0
TRANSECTS = 48
STAKES_PER_TRANSECT = TOTAL_READINGS // 2 // TRANSECTS  # 每桩位米制 + 英制各一条


def _build_records():
    """构造 4800 条混合测点：含双源重合、空白样带、临线与深雪点。"""
    records = []
    reading_seq = 0
    for t in range(TRANSECTS):
        transect = f"YL-T{t:02d}"
        for s in range(STAKES_PER_TRANSECT):
            along_m = 2.0 + s * 0.6
            downwind_m = 3.0 + (s % 20) * 0.4
            # 让一部分点落在深雪线附近或之上，另一部分为常规点。
            base_depth = 20.0 + ((s * 7) % 80)
            stake_id = f"YL-{t:02d}-{s:03d}"
            reading_seq += 1
            metric_record = {
                "reading_id": f"M-{reading_seq:05d}",
                "team": "metric",
                "survey_round": SURVEY_ROUND,
                "transect": transect,
                "segment": "metric-half",
                "stake_id": stake_id,
                "along": along_m,
                "downwind": downwind_m,
                # 每隔 25 个桩位制造一条米制空白样带。
                "depth": None if s % 25 == 0 else base_depth,
                "coord_unit": "m",
                "depth_unit": "m",
            }
            reading_seq += 1
            jitter_cm = (s % 3) * 0.6  # 0 / 0.6 / 1.2 cm，始终在 2 cm 容差内
            imperial_record = {
                "reading_id": f"I-{reading_seq:05d}",
                "team": "imperial",
                "survey_round": SURVEY_ROUND,
                "transect": transect,
                "segment": "imperial-half",
                "stake_id": stake_id,
                "along": along_m / FOOT_TO_METER,
                "downwind": downwind_m / FOOT_TO_METER,
                # 英制以英寸读入；空白桩位同样缺测。
                "depth": None if s % 25 == 0 else (base_depth + jitter_cm) / INCH_TO_CENTIMETER,
                "coord_unit": "ft",
                "depth_unit": "in",
            }
            records.append(metric_record)
            records.append(imperial_record)
    return records


def _peak_rss_mb() -> float:
    # Linux 下 ru_maxrss 单位为 KB，包含解释器本身，是更保守的峰值口径。
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def main() -> int:
    records = _build_records()
    assert len(records) == TOTAL_READINGS, len(records)

    gc.collect()
    tracemalloc.start()
    start = time.perf_counter()
    package = merge_round(
        records,
        survey_round=SURVEY_ROUND,
        deep_snow_line_cm=DEEP_SNOW_LINE_CM,
        tolerance_cm=2.0,
    )
    elapsed = time.perf_counter() - start
    _, python_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_peak = _peak_rss_mb()
    python_peak_mb = python_peak / (1024 * 1024)

    counts = package["counts"]
    assert counts["input_readings"] == TOTAL_READINGS
    assert counts["preserved_readings"] == TOTAL_READINGS
    assert counts["lost_readings"] == 0

    # 同数据再走一遍账本：幂等重试不应新增证据，也不应明显抬高资源占用。
    ledger = HandoffLedger()
    ledger.ingest_evidence(
        records, survey_round=SURVEY_ROUND, deep_snow_line_cm=DEEP_SNOW_LINE_CM,
        actor="bench", idem_key="bench-batch",
    )
    replay = ledger.ingest_evidence(
        records, survey_round=SURVEY_ROUND, deep_snow_line_cm=DEEP_SNOW_LINE_CM,
        actor="bench", idem_key="bench-batch",
    )
    assert replay["replayed"] is True
    assert len(ledger.list_documents()) == 0
    serialized = json.dumps(ledger.to_dict(), ensure_ascii=False)
    assert len(serialized) > 0

    print("=== 4800 条混合测点合单基准 ===")
    print(f"输入读数            : {counts['input_readings']}")
    print(f"证据桩位（簇）       : {counts['evidence_clusters']}")
    print(f"双源 / 单源 / 空白   : {counts['dual_source']} / {counts['single_source']} / {counts['blank_bands']}")
    print(f"深雪 / 临线          : {counts['deep_snow']} / {counts['near_line']}")
    print(f"保留 / 丢失读数      : {counts['preserved_readings']} / {counts['lost_readings']}")
    print(f"一次合单耗时         : {elapsed:.3f} s   (预算 {TIME_BUDGET_SECONDS:.0f} s)")
    print(f"Python 峰值内存      : {python_peak_mb:.1f} MB")
    print(f"进程峰值 RSS         : {rss_peak:.1f} MB   (预算 {MEMORY_BUDGET_MB:.0f} MB)")

    ok = (
        elapsed <= TIME_BUDGET_SECONDS
        and rss_peak <= MEMORY_BUDGET_MB
        and counts["lost_readings"] == 0
    )
    print("结果                 :", "通过 ✅" if ok else "超限 ❌")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

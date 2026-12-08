"""交接单 / 补充单的 CSV 导出。

导出以证据桩位为行，并把支撑该桩位的每条原始读数序列化进 ``raw_readings`` 列，
保证下游拿到的交接单仍能逐条还原米制 / 英制原始读数，不出现数据丢失。
"""

from __future__ import annotations

import csv
import io
import json

from .ledger import SIGNED, SUPPLEMENT

EXPORT_KEYS = [
    "evidence_id",
    "stake_id",
    "transect",
    "along_fence_m",
    "downwind_m",
    "classification",
    "coverage",
    "depth_spread_cm",
    "within_tolerance",
    "deep_snow",
    "near_line",
    "source_count",
    "reading_count",
    "raw_readings",
]


def _spreadsheet_safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def render_handoff_csv(document: dict) -> str:
    """渲染已签发交接单或补充单为带 BOM 的 UTF-8 CSV 文本。"""
    if document["kind"] not in (SIGNED, SUPPLEMENT):
        raise ValueError("只能导出已签发交接单或补充单。")
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, EXPORT_KEYS)
    writer.writeheader()
    for item in document["items"]:
        row = {key: item.get(key, "") for key in EXPORT_KEYS if key != "raw_readings"}
        row["raw_readings"] = json.dumps(item["readings"], ensure_ascii=False, separators=(",", ":"))
        writer.writerow({key: _spreadsheet_safe(value) for key, value in row.items()})
    header = {
        "document_id": document["document_id"],
        "kind": document["kind"],
        "supersedes": document["supersedes"],
        "actor": document["actor"],
        "note": document["note"],
        "created_at": document["created_at"],
        "checksum": document["checksum"],
    }
    # 元信息以注释行置于 CSV 顶部，数据行表头保持标准格式。
    meta = "# " + json.dumps(header, ensure_ascii=False, separators=(",", ":")) + "\n"
    return "﻿" + meta + buffer.getvalue()

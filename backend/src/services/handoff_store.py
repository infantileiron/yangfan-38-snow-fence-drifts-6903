"""交接账本的进程内单例与文件持久化。

账本只在 API 进程内使用（worker 仅消费雪深计算队列，不参与交接），因此用
线程锁保护并发、用临时文件 + 原子替换落盘到持久化的 artifacts 卷。
所有写操作在同一把锁内完成“改内存 + 落盘”，崩溃时要么是旧文件要么是新文件，
不会写出半截状态。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from fastapi import HTTPException

from src.business.handoff import HandoffLedger, LedgerError, render_handoff_csv
from src.config.settings import ARTIFACTS
from src.utils.csv_data import parse_csv

_HANDOFF_PROFILE = json.loads(
    (Path(__file__).resolve().parents[1] / "business" / "handoff" / "profile.json").read_text(encoding="utf-8")
)
_LEDGER_PATH = ARTIFACTS / "handoff" / "ledger.json"
_lock = threading.RLock()
_ledger: HandoffLedger | None = None


def _load() -> HandoffLedger:
    global _ledger
    if _ledger is None:
        if _LEDGER_PATH.is_file():
            state = json.loads(_LEDGER_PATH.read_text(encoding="utf-8"))
            _ledger = HandoffLedger.from_dict(state)
        else:
            _ledger = HandoffLedger()
    return _ledger


def _persist() -> None:
    _LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = _LEDGER_PATH.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(_ledger.to_dict(), ensure_ascii=False, separators=(",", ":"), allow_nan=False),
        encoding="utf-8",
    )
    temporary.replace(_LEDGER_PATH)


def _guard():
    return _lock


def ingest_evidence(payload: dict, actor: str) -> dict:
    with _guard():
        try:
            result = _load().ingest_evidence(
                payload["records"],
                survey_round=payload["survey_round"],
                deep_snow_line_cm=payload["deep_snow_line_cm"],
                actor=actor,
                idem_key=payload["idem_key"],
                tolerance_cm=payload.get("tolerance_cm", 2.0),
                guard_band_cm=payload.get("guard_band_cm", 2.0),
            )
        except LedgerError as exc:
            raise HTTPException(422, str(exc)) from exc
        _persist()
        return result


def ingest_evidence_csv(payload: dict, actor: str) -> dict:
    """解析分段交接 CSV 后再合单；CSV 表头与字段口径由 profile.json 约束。"""
    try:
        records = parse_csv(payload["csv"], _HANDOFF_PROFILE["columns"], key_field="reading_id")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return ingest_evidence({**payload, "records": records}, actor)


def get_evidence(evidence_id: str) -> dict:
    with _guard():
        try:
            return _load().get_evidence(evidence_id)
        except LedgerError as exc:
            raise HTTPException(404, str(exc)) from exc


def sign_document(payload: dict, actor: str) -> dict:
    with _guard():
        ledger = _load()
        evidence_ids = payload["evidence_ids"]
        try:
            document = ledger.sign_handoff(
                evidence_ids[0],
                evidence_ids=evidence_ids[1:],
                actor=actor,
                note=payload["note"],
                include_blank_bands=payload.get("include_blank_bands", True),
            )
        except LedgerError as exc:
            raise HTTPException(422, str(exc)) from exc
        _persist()
        return document


def issue_supplement(document_id: str, payload: dict, actor: str) -> dict:
    with _guard():
        try:
            document = _load().supplement(
                document_id,
                actor=actor,
                note=payload["note"],
                add_evidence_ids=payload["add_evidence_ids"],
            )
        except LedgerError as exc:
            raise HTTPException(422, str(exc)) from exc
        _persist()
        return document


def list_documents() -> list[dict]:
    with _guard():
        return _load().list_documents()


def get_document(document_id: str) -> dict:
    with _guard():
        try:
            return _load().get_document(document_id)
        except LedgerError as exc:
            raise HTTPException(404, str(exc)) from exc


def open_tasks() -> list[dict]:
    with _guard():
        return _load().open_tasks()


def document_csv(document_id: str) -> tuple[str, str]:
    with _guard():
        try:
            document = _load().get_document(document_id)
        except LedgerError as exc:
            raise HTTPException(404, str(exc)) from exc
        return render_handoff_csv(document), f"{document_id}-handoff.csv"

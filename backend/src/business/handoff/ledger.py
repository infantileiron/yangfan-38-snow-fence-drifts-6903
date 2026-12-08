"""交接证据的只追加账本。

合单引擎负责“怎么把记录合起来”，账本负责“怎么让交接可追溯且幂等”：

* 证据按 ``idem_key`` 去重，重复送达或重试直接返回已有证据，不新增证据；
* 已签发交接单一经写入即冻结，任何修改尝试都抛出 :class:`LedgerError`；
* 修正只能另发补充单，补充单引用原签发单并追加在账本末尾；
* 同一证据桩位在任一有效单据中只产生一个待办，避免多跑一趟；
* 全部状态可导出 / 恢复为 JSON，天然适配持久化与跨进程重放。
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone

from .merge import MergeError, merge_round

SIGNED = "signed"
SUPPLEMENT = "supplement"


class LedgerError(RuntimeError):
    """违反只追加 / 幂等 / 冻结规则时抛出。"""


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(payload: dict) -> str:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _new_id(prefix: str) -> str:
    seed = f"{prefix}:{_stamp()}:{_digest({'prefix': prefix})}".encode("utf-8")
    return prefix + "-" + hashlib.sha256(seed).hexdigest()[:16]


class HandoffLedger:
    """进程内只追加账本，可通过 :meth:`to_dict` / :meth:`from_dict` 持久化。"""

    def __init__(self):
        self._evidence: dict[str, dict] = {}
        self._idem_index: dict[str, str] = {}
        self._documents: list[dict] = []
        self._events: list[dict] = []

    # ------------------------------------------------------------------ 审计
    def _log(self, actor: str, action: str, subject: str) -> None:
        self._events.append({"at": _stamp(), "actor": actor, "action": action, "subject": subject})

    @property
    def events(self) -> list[dict]:
        """审计轨迹只追加，外部拿到的是副本，无法回写。"""
        return copy.deepcopy(self._events)

    # -------------------------------------------------------------- 证据合单
    def ingest_evidence(
        self,
        records,
        *,
        survey_round: str,
        deep_snow_line_cm: float,
        actor: str,
        idem_key: str,
        tolerance_cm: float = 2.0,
        guard_band_cm: float = 2.0,
    ) -> dict:
        """同轮记录合单为证据包；相同 ``idem_key`` 重试不新增证据。"""
        if not isinstance(idem_key, str) or not idem_key:
            raise LedgerError("证据幂等键不能为空。")
        existing_id = self._idem_index.get(idem_key)
        if existing_id is not None:
            self._log(actor, "evidence_replayed", existing_id)
            # 重试返回同一批证据，且不产生任何新写入。
            return {"evidence_id": existing_id, "replayed": True,
                    "evidence": copy.deepcopy(self._evidence[existing_id])}
        try:
            package = merge_round(
                records,
                survey_round=survey_round,
                deep_snow_line_cm=deep_snow_line_cm,
                tolerance_cm=tolerance_cm,
                guard_band_cm=guard_band_cm,
            )
        except MergeError as exc:
            raise LedgerError(str(exc)) from exc
        evidence_id = _new_id("EV")
        package = {**package, "evidence_id": evidence_id, "idem_key": idem_key,
                   "checksum": _digest(package), "frozen": True}
        self._evidence[evidence_id] = package
        self._idem_index[idem_key] = evidence_id
        self._log(actor, "evidence_ingested", evidence_id)
        return {"evidence_id": evidence_id, "replayed": False, "evidence": copy.deepcopy(package)}

    def get_evidence(self, evidence_id: str) -> dict:
        package = self._evidence.get(evidence_id)
        if package is None:
            raise LedgerError(f"证据 {evidence_id} 不存在。")
        return copy.deepcopy(package)

    def _evidence_ids(self) -> set[str]:
        return set(self._evidence)

    # -------------------------------------------------------------- 单据签发
    def sign_handoff(
        self,
        evidence_id: str,
        *,
        evidence_ids: list[str] | None = None,
        actor: str,
        note: str,
        include_blank_bands: bool = True,
    ) -> dict:
        """把证据中的桩位签发成交接单；单据写入后即冻结。"""
        ids = list(dict.fromkeys([evidence_id, *(evidence_ids or [])]))
        unknown = [item for item in ids if item not in self._evidence]
        if unknown:
            raise LedgerError(f"证据不存在，无法签发：{', '.join(unknown)}。")
        if not note or not note.strip():
            raise LedgerError("签发说明不能为空。")
        items = self._build_items(ids, include_blank_bands=include_blank_bands)
        document = {
            "document_id": _new_id("HD"),
            "kind": SIGNED,
            "evidence_ids": ids,
            "items": items,
            "actor": actor,
            "note": note.strip(),
            "supersedes": None,
            "created_at": _stamp(),
            "frozen": True,
        }
        document["checksum"] = _digest({k: v for k, v in document.items() if k != "checksum"})
        self._documents.append(document)
        self._log(actor, "handoff_signed", document["document_id"])
        return copy.deepcopy(document)

    def supplement(self, original_document_id: str, *, actor: str, note: str,
                   add_evidence_ids: list[str] | None = None) -> dict:
        """对已冻结原单另发补充单；原单保持不变。"""
        original = self._find_document(original_document_id)
        if original["kind"] != SIGNED:
            raise LedgerError("补充单只能针对已签发交接单。")
        extra = list(dict.fromkeys(add_evidence_ids or []))
        unknown = [item for item in extra if item not in self._evidence]
        if unknown:
            raise LedgerError(f"补充证据不存在：{', '.join(unknown)}。")
        if not extra:
            raise LedgerError("补充单至少要追加一份新证据。")
        # 原单证据已覆盖的桩位不再重复派单，只加入新增证据里的新桩位。
        known_stakes = {item["evidence_id"] for item in original["items"]}
        combined_ids = list(dict.fromkeys(original["evidence_ids"] + extra))
        candidate = self._build_items(combined_ids, include_blank_bands=True)
        new_items = [item for item in candidate if item["evidence_id"] not in known_stakes]
        document = {
            "document_id": _new_id("SP"),
            "kind": SUPPLEMENT,
            "evidence_ids": extra,
            "items": new_items,
            "actor": actor,
            "note": note.strip(),
            "supersedes": original_document_id,
            "created_at": _stamp(),
            "frozen": True,
        }
        document["checksum"] = _digest({k: v for k, v in document.items() if k != "checksum"})
        self._documents.append(document)
        self._log(actor, "supplement_issued", document["document_id"])
        return copy.deepcopy(document)

    # -------------------------------------------------------------- 读取视图
    def list_documents(self) -> list[dict]:
        return copy.deepcopy(self._documents)

    def get_document(self, document_id: str) -> dict:
        return copy.deepcopy(self._find_document(document_id))

    def open_tasks(self) -> list[dict]:
        """跨所有有效单据去重后的待办：同一桩位只出现一次，避免同桩位多跑一趟。"""
        seen: set[str] = set()
        tasks = []
        # 原签发单优先，补充单只补齐未派过的桩位。
        for document in self._documents:
            for item in document["items"]:
                if item["evidence_id"] in seen:
                    continue
                seen.add(item["evidence_id"])
                tasks.append({
                    "evidence_id": item["evidence_id"],
                    "stake_id": item["stake_id"],
                    "transect": item["transect"],
                    "classification": item["classification"],
                    "source_document": document["document_id"],
                })
        return tasks

    # -------------------------------------------------------------- 内部工具
    def _find_document(self, document_id: str) -> dict:
        for document in self._documents:
            if document["document_id"] == document_id:
                return document
        raise LedgerError(f"单据 {document_id} 不存在。")

    def _build_items(self, evidence_ids: list[str], *, include_blank_bands: bool) -> list[dict]:
        items = []
        seen_stakes: set[str] = set()
        for evidence_id in evidence_ids:
            package = self._evidence[evidence_id]
            for cluster in package["clusters"]:
                if cluster["classification"] == "空白样带" and not include_blank_bands:
                    continue
                if cluster["evidence_id"] in seen_stakes:
                    continue
                seen_stakes.add(cluster["evidence_id"])
                # 交接单保留原始读数，下游可逐条核对，不出现数据丢失。
                items.append(copy.deepcopy(cluster))
        items.sort(key=lambda item: (item["transect"], item["downwind_m"], item["evidence_id"]))
        return items

    # -------------------------------------------------------------- 持久化
    def to_dict(self) -> dict:
        return {
            "version": 1,
            "evidence": copy.deepcopy(self._evidence),
            "idem_index": dict(self._idem_index),
            "documents": copy.deepcopy(self._documents),
            "events": copy.deepcopy(self._events),
        }

    @classmethod
    def from_dict(cls, state: dict) -> "HandoffLedger":
        if state.get("version") != 1:
            raise LedgerError("不支持的账本状态版本。")
        ledger = cls()
        ledger._evidence = copy.deepcopy(state["evidence"])
        ledger._idem_index = dict(state["idem_index"])
        ledger._documents = copy.deepcopy(state["documents"])
        ledger._events = copy.deepcopy(state.get("events", []))
        return ledger

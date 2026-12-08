"""测绳队同轮交接合单的 HTTP 路由。

* 分析员提交分段记录合单（幂等）、读取证据；
* 复核员签发交接单、另发补充单；
* 任何登录角色都能读取单据、待办并导出保留原始读数的交接 CSV。

路由只做鉴权、参数透传与审计；合单与只追加规则在 business/handoff 内完成。
"""

from fastapi import APIRouter, Depends, Response

from src.config.settings import Session
from src.routes.dependencies import analyst, current_account, reviewer
from src.schemas.requests import (
    EvidenceCsvRequest,
    EvidenceRequest,
    HandoffSignRequest,
    HandoffSupplementRequest,
)
from src.services import handoff_store
from src.services.audit import record

router = APIRouter(prefix="/handoff", dependencies=[Depends(current_account)])


@router.post("/evidence/csv", status_code=201, summary="分段交接 CSV 合单为同轮证据（幂等）")
def create_evidence_from_csv(body: EvidenceCsvRequest, account=Depends(analyst)):
    payload = body.model_dump(mode="json")
    result = handoff_store.ingest_evidence_csv(payload, account.email)
    with Session.begin() as db:
        action = "evidence_replayed" if result.get("replayed") else "handoff_evidence_ingested"
        record(db, account.email, action, result["evidence_id"])
    return result


@router.post("/evidence", status_code=201, summary="分段记录合单为同轮证据（幂等）")
def create_evidence(body: EvidenceRequest, account=Depends(analyst)):
    payload = body.model_dump(mode="json")
    result = handoff_store.ingest_evidence(payload, account.email)
    with Session.begin() as db:
        action = "evidence_replayed" if result.get("replayed") else "handoff_evidence_ingested"
        record(db, account.email, action, result["evidence_id"])
    return result


@router.get("/evidence/{evidence_id}", summary="读取同轮证据包")
def read_evidence(evidence_id: str):
    return handoff_store.get_evidence(evidence_id)


@router.post("/documents", status_code=201, summary="签发交接单（写入即冻结）")
def sign_document(body: HandoffSignRequest, account=Depends(reviewer)):
    document = handoff_store.sign_document(body.model_dump(), account.email)
    with Session.begin() as db:
        record(db, account.email, "handoff_signed", document["document_id"])
    return document


@router.post("/documents/{document_id}/supplement", status_code=201,
             summary="对冻结原单另发补充单")
def supplement(document_id: str, body: HandoffSupplementRequest, account=Depends(reviewer)):
    document = handoff_store.issue_supplement(document_id, body.model_dump(), account.email)
    with Session.begin() as db:
        record(db, account.email, "handoff_supplement_issued", document["document_id"])
    return document


@router.get("/documents", summary="列出交接单与补充单")
def list_documents():
    return {"documents": handoff_store.list_documents()}


@router.get("/documents/{document_id}", summary="读取单份交接单据")
def read_document(document_id: str):
    return handoff_store.get_document(document_id)


@router.get("/tasks", summary="跨单据去重后的待办（同桩位只派一次）")
def read_tasks():
    return {"tasks": handoff_store.open_tasks()}


@router.get("/documents/{document_id}/csv", summary="导出保留原始读数的交接单")
def export_document(document_id: str):
    contents, filename = handoff_store.document_csv(document_id)
    return Response(
        contents,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

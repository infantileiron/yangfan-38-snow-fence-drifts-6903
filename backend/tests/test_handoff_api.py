"""交接合单 HTTP 接口的集成测试。

不依赖 MySQL / Redis：用 FastAPI 依赖覆盖鉴权，把审计落库替换为内存记录，
账本落到临时目录，端到端验证合单、幂等、签发冻结、补充单、待办去重与 CSV 导出。
"""

import importlib
import os
import tempfile
import unittest
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("JWT_ISSUER", "test-issuer")
_ARTIFACTS = tempfile.mkdtemp(prefix="handoff-api-")
os.environ["ARTIFACTS_DIR"] = _ARTIFACTS

from fastapi.testclient import TestClient  # noqa: E402

from src.main import app  # noqa: E402
from src.routes import dependencies  # noqa: E402
from src.services import handoff_store  # noqa: E402

ANALYST = SimpleNamespace(email="analyst@demo.local", role="analyst")
REVIEWER = SimpleNamespace(email="reviewer@demo.local", role="reviewer")
VIEWER = SimpleNamespace(email="viewer@demo.local", role="viewer")

audit_log = []


def _override_account():
    return _override_account.account


def _noop_record(db, actor, action, subject):
    audit_log.append({"actor": actor, "action": action, "subject": subject})


# 只覆盖最底层的账号依赖；analyst / reviewer 仍走真实的角色判断，
# 因此切换账号角色就能验证 403，正常角色则正常放行。
app.dependency_overrides[dependencies.current_account] = _override_account

# 路由模块在导入时已绑定 record 名字，这里替换其引用以避免触碰数据库。
from src.routes import handoff as handoff_routes  # noqa: E402

handoff_routes.record = _noop_record
client = TestClient(app)

FOOT = 0.3048
INCH = 2.54


def metric(reading_id, stake, along, downwind, depth):
    return {
        "reading_id": reading_id, "team": "metric", "survey_round": "R-API",
        "transect": "T1", "segment": "metric-half", "stake_id": stake,
        "along": along, "downwind": downwind, "depth": depth,
        "coord_unit": "m", "depth_unit": "m",
    }


def imperial(reading_id, stake, along_m, downwind_m, depth_cm):
    return {
        "reading_id": reading_id, "team": "imperial", "survey_round": "R-API",
        "transect": "T1", "segment": "imperial-half", "stake_id": stake,
        "along": along_m / FOOT, "downwind": downwind_m / FOOT,
        "depth": None if depth_cm is None else depth_cm / INCH,
        "coord_unit": "ft", "depth_unit": "in",
    }


class HandoffApiTests(unittest.TestCase):
    def setUp(self):
        audit_log.clear()
        # 每个用例使用全新的内存账本并清掉落盘文件，互不干扰。
        handoff_store._ledger = None
        handoff_store._LEDGER_PATH.unlink(missing_ok=True)
        self.records = [
            metric("M-1", "S-1", 10.0, 5.0, 80.0),
            imperial("I-1", "S-1", 10.0, 5.0, 81.2),
            metric("M-2", "S-2", 12.0, 6.0, 56.5),  # 临线（守卫带内）
            imperial("I-3", "S-3", 14.0, 7.0, None),  # 英制空白样带
        ]

    def _ingest(self, idem_key="batch-1"):
        _override_account.account = ANALYST
        return client.post("/api/handoff/evidence", json={
            "records": self.records, "survey_round": "R-API",
            "deep_snow_line_cm": 57.0, "idem_key": idem_key,
        })

    def test_ingest_is_idempotent_and_persists(self):
        first = self._ingest()
        self.assertEqual(first.status_code, 201, first.text)
        evidence_id = first.json()["evidence_id"]
        self.assertFalse(first.json()["replayed"])

        second = self._ingest()
        self.assertEqual(second.status_code, 201)
        self.assertTrue(second.json()["replayed"])
        self.assertEqual(second.json()["evidence_id"], evidence_id)

        # 落盘文件存在，且重新加载后证据仍在（持久化）。
        self.assertTrue(handoff_store._LEDGER_PATH.is_file())
        handoff_store._ledger = None
        got = client.get(f"/api/handoff/evidence/{evidence_id}")
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.json()["counts"]["lost_readings"], 0)

    def test_viewer_cannot_ingest(self):
        _override_account.account = VIEWER
        response = client.post("/api/handoff/evidence", json={
            "records": self.records, "survey_round": "R-API",
            "deep_snow_line_cm": 57.0, "idem_key": "batch-x",
        })
        self.assertEqual(response.status_code, 403)

    def test_full_sign_supplement_dedup_and_export_flow(self):
        evidence_id = self._ingest().json()["evidence_id"]

        # 复核员签发交接单。
        _override_account.account = REVIEWER
        signed = client.post("/api/handoff/documents", json={
            "evidence_ids": [evidence_id], "note": "首次签发",
        })
        self.assertEqual(signed.status_code, 201, signed.text)
        document_id = signed.json()["document_id"]
        self.assertTrue(signed.json()["frozen"])

        # 分析员再交一批：含旧桩位 S-1（重复送达）+ 新桩位 S-9。
        _override_account.account = ANALYST
        more = self.records + [metric("M-9", "S-9", 20.0, 9.0, 95.0)]
        extra = client.post("/api/handoff/evidence", json={
            "records": more, "survey_round": "R-API",
            "deep_snow_line_cm": 57.0, "idem_key": "batch-2",
        }).json()["evidence_id"]

        # 复核员发补充单，旧桩位不重复派，只补 S-9。
        _override_account.account = REVIEWER
        supplement = client.post(f"/api/handoff/documents/{document_id}/supplement", json={
            "note": "补埋人深雪点", "add_evidence_ids": [extra],
        })
        self.assertEqual(supplement.status_code, 201, supplement.text)
        dispatched = [item["stake_id"] for item in supplement.json()["items"]]
        self.assertEqual(dispatched, ["S-9"])
        self.assertEqual(supplement.json()["supersedes"], document_id)

        # 原单未被改动，仍只含原始 3 个桩位证据。
        original = client.get(f"/api/handoff/documents/{document_id}").json()
        self.assertEqual(len(original["items"]), 3)

        # 待办跨单据去重。
        tasks = client.get("/api/handoff/tasks").json()["tasks"]
        ids = [t["evidence_id"] for t in tasks]
        self.assertEqual(len(ids), len(set(ids)))

        # 导出 CSV 内嵌原始读数。
        csv_resp = client.get(f"/api/handoff/documents/{document_id}/csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("raw_readings", csv_resp.text)
        self.assertIn("M-1", csv_resp.text)

    def test_analyst_cannot_sign(self):
        evidence_id = self._ingest().json()["evidence_id"]
        _override_account.account = ANALYST
        response = client.post("/api/handoff/documents", json={
            "evidence_ids": [evidence_id], "note": "越权签发",
        })
        self.assertEqual(response.status_code, 403)

    def test_invalid_round_returns_422(self):
        self.records[0]["survey_round"] = "OTHER"
        response = self._ingest("bad-round")
        self.assertEqual(response.status_code, 422)
        self.assertIn("轮次", response.json()["detail"])

    def test_csv_endpoint_parses_units_and_is_idempotent(self):
        header = ("reading_id,team,survey_round,transect,segment,stake_id,along,downwind,"
                  "depth,coord_unit,depth_unit,idem_key")
        lines = [
            header,
            "M-C1,metric,R-CSV,T1,half-a,SC1,10,5,80,m,m,k-csv",
            # 英尺/英寸读数：10m≈32.808ft，81.2cm≈32in
            "I-C1,imperial,R-CSV,T1,half-b,SC1,32.8084,16.4042,31.9685,ft,in,k-csv",
        ]
        _override_account.account = ANALYST
        first = client.post("/api/handoff/evidence/csv", json={
            "csv": "\n".join(lines), "survey_round": "R-CSV",
            "deep_snow_line_cm": 57.0, "idem_key": "csv-batch",
        })
        self.assertEqual(first.status_code, 201, first.text)
        body = first.json()
        self.assertFalse(body["replayed"])
        cluster = body["evidence"]["clusters"][0]
        self.assertEqual(cluster["reading_count"], 2)
        self.assertEqual(cluster["coverage"], "dual_source")
        self.assertTrue(cluster["within_tolerance"])

        # 同幂等键重发不新增证据。
        second = client.post("/api/handoff/evidence/csv", json={
            "csv": "\n".join(lines), "survey_round": "R-CSV",
            "deep_snow_line_cm": 57.0, "idem_key": "csv-batch",
        })
        self.assertTrue(second.json()["replayed"])
        self.assertEqual(second.json()["evidence_id"], body["evidence_id"])

        # 表头错误被拒。
        bad = client.post("/api/handoff/evidence/csv", json={
            "csv": "reading_id,team\nx,metric\n", "survey_round": "R-CSV",
            "deep_snow_line_cm": 57.0, "idem_key": "csv-bad",
        })
        self.assertEqual(bad.status_code, 422)


if __name__ == "__main__":
    unittest.main()

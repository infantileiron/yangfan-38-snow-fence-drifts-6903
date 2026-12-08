"""测绳队同轮交接合单的单元测试。

覆盖叙事中的每个约束：双单位归一、2 cm 容差归并、深雪保守并集、临线守卫、
空白样带、零丢失、幂等重试、原单冻结与补充单、同桩位不重复派单。
"""

import math
import unittest

from src.business.handoff import (
    HandoffLedger,
    LedgerError,
    MergeError,
    render_handoff_csv,
)
from src.business.handoff.merge import (
    BLANK_BAND,
    DEEP_SNOW,
    DUAL_SOURCE,
    IMPERIAL,
    METRIC,
    NEAR_LINE,
    NORMAL,
    SINGLE_IMPERIAL,
    SINGLE_METRIC,
    merge_round,
)
from src.business.handoff.units import (
    FOOT_TO_METER,
    INCH_TO_CENTIMETER,
    to_centimeters,
    to_meters,
)

ROUND = "R-2026-12-08"
LINE = 57.0


def record(reading_id, team, transect, along, downwind, depth, unit,
           stake_id=None, segment="", survey_round=ROUND, idem_key=None):
    return {
        "reading_id": reading_id,
        "team": team,
        "survey_round": survey_round,
        "transect": transect,
        "segment": segment,
        "stake_id": stake_id,
        "along": along,
        "downwind": downwind,
        "depth": depth,
        "coord_unit": "ft" if team == IMPERIAL else "m",
        "depth_unit": "in" if team == IMPERIAL else "m",
        "unit_hint": unit,
        "idem_key": idem_key or reading_id,
    }


def metric(reading_id, transect, along, downwind, depth, **kwargs):
    return record(reading_id, METRIC, transect, along, downwind, depth, "m", **kwargs)


def imperial(reading_id, transect, along_ft, downwind_ft, depth_in, **kwargs):
    return record(reading_id, IMPERIAL, transect, along_ft, downwind_ft, depth_in, "ft", **kwargs)


class UnitConversionTests(unittest.TestCase):
    def test_feet_and_inches_convert_to_metric(self):
        self.assertAlmostEqual(to_meters(1, "ft"), FOOT_TO_METER)
        self.assertAlmostEqual(to_meters(10, "英尺"), 10 * FOOT_TO_METER)
        self.assertAlmostEqual(to_centimeters(1, "in"), INCH_TO_CENTIMETER)
        self.assertAlmostEqual(to_centimeters(10, "m"), 10.0)
        self.assertAlmostEqual(to_meters(12, "m"), 12.0)

    def test_rejects_unknown_unit_and_negative(self):
        with self.assertRaises(ValueError):
            to_meters(1, "cubit")
        with self.assertRaises(ValueError):
            to_centimeters(-1, "m")


class MergeRoundTests(unittest.TestCase):
    def test_dual_unit_same_stake_merges_keeps_both_raw_readings(self):
        # 英尺读数换算后与米制读数相差不到 2 cm，落在误差内容差内。
        records = [
            metric("M-1", "T1", 10.0, 5.0, 60.0, stake_id="S-1", segment="half-1"),
            imperial("I-1", "T1", 10.0 / FOOT_TO_METER, 5.0 / FOOT_TO_METER,
                     (60.0 + 1.5) / INCH_TO_CENTIMETER, stake_id="S-1", segment="half-2"),
        ]
        package = merge_round(records, survey_round=ROUND, deep_snow_line_cm=LINE)
        self.assertEqual(package["counts"]["input_readings"], 2)
        self.assertEqual(package["counts"]["evidence_clusters"], 1)
        self.assertEqual(package["counts"]["lost_readings"], 0)
        cluster = package["clusters"][0]
        self.assertEqual(cluster["coverage"], DUAL_SOURCE)
        self.assertTrue(cluster["within_tolerance"])
        self.assertEqual(len(cluster["readings"]), 2)
        # 原始读数与原始单位原样保留。
        raw_units = {r["raw"]["coord_unit"] for r in cluster["readings"]}
        self.assertEqual(raw_units, {"m", "ft"})

    def test_spatial_tolerance_without_stake_id(self):
        # 无桩号、坐标相差 1.5 cm（< 2 cm）应归并为同一证据。
        records = [
            metric("M-2", "T2", 20.0, 8.0, 30.0),
            metric("M-3", "T2", 20.015, 8.0, 31.0),
            # 远在 2 cm 之外，单独成簇。
            metric("M-4", "T2", 21.0, 8.0, 31.0),
        ]
        package = merge_round(records, survey_round=ROUND, deep_snow_line_cm=LINE)
        self.assertEqual(package["counts"]["evidence_clusters"], 2)

    def test_depths_differing_more_than_tolerance_flagged_but_kept(self):
        records = [
            metric("M-5", "T3", 30.0, 9.0, 40.0, stake_id="S-5"),
            imperial("I-5", "T3", 30.0 / FOOT_TO_METER, 9.0 / FOOT_TO_METER,
                     50.0 / INCH_TO_CENTIMETER, stake_id="S-5"),
        ]
        package = merge_round(records, survey_round=ROUND, deep_snow_line_cm=LINE)
        cluster = package["clusters"][0]
        self.assertFalse(cluster["within_tolerance"])
        # 超差不丢数据，两条读数都还在。
        self.assertEqual(cluster["reading_count"], 2)
        self.assertEqual(package["counts"]["tolerance_breaches"], 1)

    def test_conservative_deep_snow_union_and_guard_band(self):
        # 先到的略低于深雪线（守卫带内），后到的刚过线：并集判深雪。
        records = [
            metric("M-6", "T4", 40.0, 10.0, LINE - 1.0, stake_id="S-6"),
            imperial("I-6", "T4", 40.0 / FOOT_TO_METER, 10.0 / FOOT_TO_METER,
                     (LINE + 0.5) / INCH_TO_CENTIMETER, stake_id="S-6"),
        ]
        package = merge_round(records, survey_round=ROUND, deep_snow_line_cm=LINE)
        self.assertEqual(package["clusters"][0]["classification"], DEEP_SNOW)

        # 两支队伍都略低于线，但落在 2 cm 守卫带 -> 临线复核，不漏判也不冒判深雪。
        guard = [
            metric("M-7", "T4", 41.0, 10.0, LINE - 1.5, stake_id="S-7"),
            metric("M-8", "T4", 41.001, 10.0, LINE - 1.2, stake_id="S-7"),
        ]
        guard_package = merge_round(guard, survey_round=ROUND, deep_snow_line_cm=LINE)
        cluster = guard_package["clusters"][0]
        self.assertEqual(cluster["classification"], NEAR_LINE)
        self.assertFalse(cluster["deep_snow"])

        # 明显低于线 -> 常规点。
        normal = [metric("M-9", "T4", 42.0, 10.0, 10.0, stake_id="S-9")]
        self.assertEqual(
            merge_round(normal, survey_round=ROUND, deep_snow_line_cm=LINE)["clusters"][0]["classification"],
            NORMAL,
        )

    def test_blank_band_preserved_and_union_completes_coverage(self):
        # 米制认出走廊（有读数），英制在同段只交空白样带（depth 为空）。
        records = [
            metric("M-10", "T5", 50.0, 12.0, 80.0, stake_id="S-10"),
            imperial("I-10", "T5", 50.0 / FOOT_TO_METER, 12.0 / FOOT_TO_METER, None, stake_id="S-10"),
        ]
        package = merge_round(records, survey_round=ROUND, deep_snow_line_cm=LINE)
        cluster = package["clusters"][0]
        # 有任一实测读数即可判深雪，空白读数不覆盖结论但被保留。
        self.assertEqual(cluster["classification"], DEEP_SNOW)
        self.assertEqual(cluster["coverage"], SINGLE_METRIC)
        self.assertEqual(cluster["reading_count"], 2)

        # 完全没有实测读数的孤立空白样带保留为空白证据。
        blank = [imperial("I-11", "T6", 60.0, 13.0, None)]
        blank_package = merge_round(blank, survey_round=ROUND, deep_snow_line_cm=LINE)
        self.assertEqual(blank_package["clusters"][0]["classification"], BLANK_BAND)
        self.assertEqual(blank_package["counts"]["blank_bands"], 1)

    def test_single_source_coverage_labels(self):
        only_metric = merge_round([metric("M-12", "T7", 70.0, 1.0, 20.0)],
                                  survey_round=ROUND, deep_snow_line_cm=LINE)
        self.assertEqual(only_metric["clusters"][0]["coverage"], SINGLE_METRIC)
        only_imperial = merge_round(
            [imperial("I-12", "T8", 70.0, 1.0, 20.0 / INCH_TO_CENTIMETER)],
            survey_round=ROUND, deep_snow_line_cm=LINE,
        )
        self.assertEqual(only_imperial["clusters"][0]["coverage"], SINGLE_IMPERIAL)

    def test_rejects_mixed_round_and_duplicate_ids(self):
        good = metric("M-13", "T9", 1.0, 1.0, 20.0)
        other = metric("M-14", "T9", 2.0, 1.0, 20.0, survey_round="OTHER")
        with self.assertRaises(MergeError):
            merge_round([good, other], survey_round=ROUND, deep_snow_line_cm=LINE)
        duplicate = metric("M-13", "T9", 3.0, 1.0, 20.0)
        with self.assertRaises(MergeError):
            merge_round([good, duplicate], survey_round=ROUND, deep_snow_line_cm=LINE)

    def test_position_conflict_detected_for_shared_stake(self):
        records = [
            metric("M-15", "TA", 10.0, 1.0, 20.0, stake_id="SAME"),
            metric("M-16", "TA", 10.5, 1.0, 20.0, stake_id="SAME"),
        ]
        package = merge_round(records, survey_round=ROUND, deep_snow_line_cm=LINE)
        self.assertTrue(package["clusters"][0]["position_conflict"])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.ledger = HandoffLedger()
        self.records = [
            metric("M-20", "T1", 10.0, 5.0, 80.0, stake_id="S-20"),
            imperial("I-20", "T1", 10.0 / FOOT_TO_METER, 5.0 / FOOT_TO_METER,
                     81.0 / INCH_TO_CENTIMETER, stake_id="S-20"),
        ]

    def _ingest(self, idem_key="batch-1"):
        return self.ledger.ingest_evidence(
            self.records, survey_round=ROUND, deep_snow_line_cm=LINE,
            actor="analyst@demo.local", idem_key=idem_key,
        )

    def test_retry_with_same_idempotency_key_adds_no_evidence(self):
        first = self._ingest()
        second = self._ingest()
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["evidence_id"], second["evidence_id"])
        self.assertEqual(len(self.ledger.list_documents()), 0)
        self.assertEqual(
            [event["action"] for event in self.ledger.events],
            ["evidence_ingested", "evidence_replayed"],
        )

    def test_signed_document_is_frozen_and_supplement_references_it(self):
        evidence_id = self._ingest()["evidence_id"]
        signed = self.ledger.sign_handoff(evidence_id, actor="reviewer@demo.local", note="首次签发")
        self.assertTrue(signed["frozen"])

        # 新证据里出现一个新桩位，通过补充单追加，原单保持不变。
        extra = [metric("M-21", "T2", 11.0, 6.0, 90.0, stake_id="S-21")]
        extra_id = self.ledger.ingest_evidence(
            extra, survey_round=ROUND, deep_snow_line_cm=LINE,
            actor="analyst@demo.local", idem_key="batch-2",
        )["evidence_id"]
        supplement = self.ledger.supplement(
            signed["document_id"], actor="reviewer@demo.local",
            note="补埋人深雪点", add_evidence_ids=[extra_id],
        )
        self.assertEqual(supplement["supersedes"], signed["document_id"])
        self.assertEqual(len(supplement["items"]), 1)

        # 原单内容与校验和均未被改动。
        untouched = self.ledger.get_document(signed["document_id"])
        self.assertEqual(untouched["checksum"], signed["checksum"])
        self.assertEqual(len(untouched["items"]), 1)

    def test_supplement_does_not_redispatch_known_stake(self):
        evidence_id = self._ingest()["evidence_id"]
        signed = self.ledger.sign_handoff(evidence_id, actor="reviewer@demo.local", note="签")
        # 补充证据包含旧桩位（重复送达）+ 一个新桩位。
        mixed = self.records + [metric("M-22", "T3", 12.0, 7.0, 95.0, stake_id="S-22")]
        mixed_id = self.ledger.ingest_evidence(
            mixed, survey_round=ROUND, deep_snow_line_cm=LINE,
            actor="analyst@demo.local", idem_key="batch-3",
        )["evidence_id"]
        supplement = self.ledger.supplement(
            signed["document_id"], actor="reviewer@demo.local",
            note="只补新点", add_evidence_ids=[mixed_id],
        )
        dispatched = {item["evidence_id"] for item in supplement["items"]}
        self.assertNotIn(f"EV-S-20", dispatched)
        self.assertIn("EV-S-22", dispatched)

    def test_open_tasks_deduplicate_same_stake(self):
        evidence_id = self._ingest()["evidence_id"]
        signed = self.ledger.sign_handoff(evidence_id, actor="reviewer@demo.local", note="签")
        extra_id = self.ledger.ingest_evidence(
            [metric("M-23", "T4", 13.0, 8.0, 70.0, stake_id="S-23")],
            survey_round=ROUND, deep_snow_line_cm=LINE,
            actor="analyst@demo.local", idem_key="batch-4",
        )["evidence_id"]
        self.ledger.supplement(signed["document_id"], actor="reviewer@demo.local",
                               note="补", add_evidence_ids=[extra_id])
        tasks = self.ledger.open_tasks()
        evidence_ids = [task["evidence_id"] for task in tasks]
        self.assertEqual(len(evidence_ids), len(set(evidence_ids)))
        self.assertEqual(len(tasks), 2)

    def test_sign_requires_evidence_and_note(self):
        with self.assertRaises(LedgerError):
            self.ledger.sign_handoff("EV-missing", actor="r", note="x")
        evidence_id = self._ingest()["evidence_id"]
        with self.assertRaises(LedgerError):
            self.ledger.sign_handoff(evidence_id, actor="r", note="  ")

    def test_state_round_trip_preserves_append_only_history(self):
        evidence_id = self._ingest()["evidence_id"]
        self.ledger.sign_handoff(evidence_id, actor="reviewer@demo.local", note="签")
        restored = HandoffLedger.from_dict(self.ledger.to_dict())
        self.assertEqual(len(restored.list_documents()), 1)
        self.assertEqual(restored.get_evidence(evidence_id)["checksum"],
                         self.ledger.get_evidence(evidence_id)["checksum"])


class ExportTests(unittest.TestCase):
    def test_handoff_csv_embeds_raw_readings(self):
        ledger = HandoffLedger()
        records = [metric("M-30", "T1", 10.0, 5.0, 80.0, stake_id="S-30")]
        evidence_id = ledger.ingest_evidence(
            records, survey_round=ROUND, deep_snow_line_cm=LINE,
            actor="a", idem_key="k-30",
        )["evidence_id"]
        document = ledger.sign_handoff(evidence_id, actor="r", note="导出")
        csv_text = render_handoff_csv(document)
        self.assertIn("raw_readings", csv_text)
        self.assertIn("M-30", csv_text)
        self.assertIn(document["document_id"], csv_text)
        self.assertTrue(csv_text.startswith("﻿"))


if __name__ == "__main__":
    unittest.main()

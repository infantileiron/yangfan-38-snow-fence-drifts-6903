from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from typing import Annotated

from src.constants.workflow import Decision

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Request):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Import(Request):
    name: Name
    csv: Annotated[str, StringConstraints(min_length=1, max_length=1_000_000)]


class RunRequest(Request):
    dataset_id: Annotated[str, StringConstraints(min_length=36, max_length=36)]
    label: Name
    parameter: FiniteFloat


class ReviewRequest(Request):
    decision: Decision
    samples: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=120)]], Field(max_length=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]


class HandoffRecord(BaseModel):
    # 允许各队带来的额外原始字段，它们会随原始读数原样保留。
    model_config = ConfigDict(extra="allow")
    reading_id: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    team: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    survey_round: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    transect: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    coord_unit: Annotated[str, StringConstraints(min_length=1, max_length=20)]
    along: FiniteFloat
    downwind: FiniteFloat
    depth: FiniteFloat | None = None
    depth_unit: Annotated[str | None, StringConstraints(max_length=20)] = None
    stake_id: Annotated[str | None, StringConstraints(max_length=120)] = None
    segment: Annotated[str | None, StringConstraints(max_length=120)] = None
    idem_key: Annotated[str | None, StringConstraints(max_length=160)] = None


class EvidenceRequest(Request):
    records: Annotated[list[HandoffRecord], Field(min_length=1, max_length=5000)]
    survey_round: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    deep_snow_line_cm: FiniteFloat
    idem_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    tolerance_cm: FiniteFloat = 2.0
    guard_band_cm: FiniteFloat = 2.0


class HandoffSignRequest(Request):
    evidence_ids: Annotated[list[Annotated[str, StringConstraints(min_length=8, max_length=64)]],
                            Field(min_length=1, max_length=200)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]
    include_blank_bands: bool = True


class HandoffSupplementRequest(Request):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]
    add_evidence_ids: Annotated[list[Annotated[str, StringConstraints(min_length=8, max_length=64)]],
                                Field(min_length=1, max_length=200)]


class EvidenceCsvRequest(Request):
    csv: Annotated[str, StringConstraints(min_length=1, max_length=2_000_000)]
    survey_round: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    deep_snow_line_cm: FiniteFloat
    idem_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    tolerance_cm: FiniteFloat = 2.0
    guard_band_cm: FiniteFloat = 2.0

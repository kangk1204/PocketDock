"""Versioned pocket checks. Panel compound filters are an independent setting."""

from typing import Literal

Policy = Literal["standard", "af2-score", "af2-confidence"]
VERSION = "pocket-v1"
LIMITS = {"standard": (0.50, 80), "af2-score": (0.40, 80), "af2-confidence": (0.50, 70)}
NAMES = {"standard": "표준", "af2-score": "탐색용 A · 점수 0.40 / 평균 pLDDT 80",
         "af2-confidence": "탐색용 B · 점수 0.50 / 평균 pLDDT 70"}
# Release allowlist. Add an arm only after independent held-out validation
# and review of its evidence. A request, setting or uploaded file cannot opt in.
RELEASED = frozenset()


def fields(req):
    return {key: req.get(key) for key in ("quality_policy", "quality_version")}


def caption(req):
    if not req.get("quality_policy") or not req.get("quality_version"):
        return "미기록"
    if req.get("mode") == "manual":
        return "직접 지정 · 자동 품질 검사 생략"
    return NAMES.get(req["quality_policy"], "미기록") + " · " + req["quality_version"]


def check(req, *, panel=False):
    policy = req.get("quality_policy", "standard")
    if req.get("quality_version", VERSION) != VERSION:
        raise ValueError("저장된 포켓 기준의 버전이 달라 새로 선택해야 합니다.")
    if policy == "standard":
        return policy
    if panel or req.get("mode") != "auto" or req.get("pocket") is not None:
        raise ValueError("탐색용 기준은 워크벤치 자동 비교에서만 사용할 수 있습니다.")
    if policy not in RELEASED or policy not in LIMITS:
        raise ValueError("독립 검증을 마치지 않은 탐색용 기준입니다.")
    return policy


def normalize_previous(previous):
    """Only for comparing identical retries of pre-versioned requests."""
    if "quality_policy" not in previous and "quality_version" not in previous:
        previous.update(quality_policy="standard", quality_version=VERSION)

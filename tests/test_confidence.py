"""신뢰도 산정 로직 테스트.

핵심 불변식: 같은 계열의 근거가 아무리 많아도 서로 다른 계열 2개를 이기지
못한다. 이것이 "중복 = 신뢰"를 편향 없이 구현한 형태다.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from gunae_map.score.confidence import (
    F_INSTITUTIONAL,
    F_LOCATION,
    F_OFFICIAL,
    F_SIGHTING,
    SIGHTING_CAP,
    Evidence,
    compute,
    recency_weight,
)

TODAY = date(2026, 8, 12)


def sighting(months_ago: int = 1, verdict: str = "open") -> Evidence:
    return Evidence(
        family=F_SIGHTING,
        verdict=verdict,
        observed_at=TODAY - timedelta(days=int(months_ago * 30.44)),
    )


# --- 최신성 감쇠 -------------------------------------------------------------

def test_fresh_evidence_full_weight():
    assert recency_weight(TODAY, today=TODAY) == pytest.approx(1.0)


def test_two_year_old_evidence_halves():
    two_years = TODAY - timedelta(days=731)
    assert recency_weight(two_years, today=TODAY) == pytest.approx(0.5, abs=0.01)


def test_unknown_date_gets_midpoint():
    assert recency_weight(None, today=TODAY) == 0.5


# --- 계열 포화: 사용자 통찰의 핵심 검증 -------------------------------------

def test_sightings_saturate_within_family():
    """목격 근거는 개수가 늘어도 상한에서 포화한다."""
    many = compute([sighting() for _ in range(50)], today=TODAY)
    assert many.breakdown[F_SIGHTING] == pytest.approx(SIGHTING_CAP)


def test_many_sightings_alone_cannot_reach_grade_a():
    """유튜브 영상 50개만으로는 A가 될 수 없다 — 계열이 하나뿐이므로."""
    result = compute([sighting() for _ in range(50)], today=TODAY)
    assert result.families_hit == 1
    assert result.grade != "A"


def test_two_families_beat_one_saturated_family():
    """서로 다른 계열 2개가 한 계열의 대량 중복을 이긴다."""
    one_family = compute([sighting() for _ in range(50)], today=TODAY)
    two_families = compute(
        [sighting(), sighting()], legal_status="clear", today=TODAY
    )
    assert two_families.total > one_family.total
    assert two_families.families_hit == 2


def test_grade_a_requires_two_families():
    """점수가 충분해도 계열이 하나면 A를 주지 않는다."""
    single = compute(
        [Evidence(F_OFFICIAL, "open", TODAY)] + [sighting() for _ in range(3)],
        today=TODAY,
    )
    # 공식 고지(3.0) + 목격 포화(≤4.5) = 계열 2개이므로 A 가능
    assert single.families_hit == 2

    only_sightings = compute([sighting() for _ in range(100)], today=TODAY)
    assert only_sightings.grade != "A"


def test_location_family_does_not_count_toward_grade_a():
    """카카오 POI는 위치 확정용이지 개방 증거가 아니다."""
    result = compute(
        [Evidence(F_LOCATION, "open", TODAY), sighting()],
        today=TODAY,
    )
    assert result.families_hit == 1


# --- 제도적 근거 -------------------------------------------------------------

def test_clear_license_scores_higher_than_gray():
    clear = compute([], legal_status="clear", today=TODAY)
    gray = compute([], legal_status="gray", today=TODAY)
    assert clear.total > gray.total
    assert clear.breakdown[F_INSTITUTIONAL] == 3.0
    assert gray.breakdown[F_INSTITUTIONAL] == 0.5


def test_gray_license_alone_is_held():
    """집단급식소로만 신고된 곳은 다른 근거 없이 공개하지 않는다."""
    assert compute([], legal_status="gray", today=TODAY).grade == "hold"


def test_unknown_license_contributes_nothing():
    assert F_INSTITUTIONAL not in compute([], legal_status="unknown").breakdown


# --- 부정 근거 ---------------------------------------------------------------

def test_recent_negative_forces_hold_regardless_of_score():
    """점수가 A급이어도 최근 부정 근거가 있으면 보류한다."""
    result = compute(
        [
            Evidence(F_OFFICIAL, "open", TODAY - timedelta(days=400)),
            sighting(months_ago=2),
            sighting(months_ago=3),
            Evidence(F_SIGHTING, "closed", TODAY - timedelta(days=30)),
        ],
        legal_status="clear",
        today=TODAY,
    )
    assert result.grade == "hold"
    assert result.hold_reason is not None


def test_old_negative_penalizes_but_does_not_force_hold():
    old_negative = Evidence(F_SIGHTING, "restricted", TODAY - timedelta(days=1500))
    result = compute([old_negative], legal_status="clear", today=TODAY)
    assert result.hold_reason is None
    assert result.breakdown["negative"] < 0


def test_duplicate_negatives_penalize_once():
    """같은 폐쇄 사실을 여러 곳이 언급해도 두 배로 감점하지 않는다."""
    one = compute(
        [Evidence(F_SIGHTING, "closed", TODAY - timedelta(days=800))],
        legal_status="clear", today=TODAY,
    )
    three = compute(
        [Evidence(F_SIGHTING, "closed", TODAY - timedelta(days=800))] * 3,
        legal_status="clear", today=TODAY,
    )
    assert one.total == pytest.approx(three.total)


# --- 등급 경계 ---------------------------------------------------------------

def test_no_evidence_is_held():
    assert compute([], today=TODAY).grade == "hold"


def test_clear_license_alone_lands_in_b():
    """영업신고만으로 3.0 — B등급. 개방이 합법이지만 실제 목격은 없는 상태."""
    result = compute([], legal_status="clear", today=TODAY)
    assert result.grade == "B"


def test_full_corroboration_reaches_a():
    result = compute(
        [
            Evidence(F_OFFICIAL, "open", TODAY),
            sighting(months_ago=1),
            sighting(months_ago=4),
            Evidence(F_LOCATION, "open", TODAY),
        ],
        legal_status="clear",
        today=TODAY,
    )
    assert result.grade == "A"
    assert result.total >= 6.0

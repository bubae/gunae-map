"""계열 기반 교차검증 신뢰도 산정.

핵심 아이디어: 여러 출처에서 중복 검출되는 값일수록 신뢰도가 높다. 다만 단순
중복 카운트는 편향된다 — 블로그가 서로 베끼거나 여러 사이트가 같은 인허가
데이터를 재게시하면 "독립 근거 10개"처럼 보이지만 실제로는 1개다.

그래서 근거를 출처 계열(family)로 묶고, **계열 내부는 로그로 포화**시키되
**서로 다른 계열이 일치할 때만** 점수를 크게 올린다. 등급 A는 서로 다른 계열
2개 이상을 요구하므로 유튜브 영상 10개만으로는 A가 될 수 없다.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime

# --- 계열 -------------------------------------------------------------------
F_INSTITUTIONAL = "F1"  # 인허가 등 제도적 근거
F_LOCATION = "F2"       # 지도 POI (위치 확정용, 개방 증거 아님)
F_SIGHTING = "F3"       # 유튜브/블로그 등 1차 목격
F_OFFICIAL = "F4"       # 기관 공식 고지

# 계열별 배점
SCORE_LICENSE_CLEAR = 3.0   # 일반음식점/휴게음식점 영업신고
SCORE_LICENSE_ADDR = 1.5    # 같은 주소에 영업신고 업소가 있음 (건물 단위 대조)
SCORE_LICENSE_GRAY = 0.5    # 집단급식소로만 신고 — 존재만 확인, 개방은 미확인
SCORE_LOCATION = 0.5
SCORE_OFFICIAL = 3.0
SIGHTING_COEFF = 1.5
SIGHTING_CAP = 4.5
NEGATIVE_PENALTY = -4.0

# 개방 정책은 자주 바뀐다 — 2년 반감기.
RECENCY_HALF_LIFE_YEARS = 2.0

# 최근 부정 근거는 등급과 무관하게 보류시킨다.
RECENT_NEGATIVE_MONTHS = 12

GRADE_A_MIN = 6.0
GRADE_B_MIN = 3.0
GRADE_C_MIN = 1.0
GRADE_A_MIN_FAMILIES = 2

NEGATIVE_VERDICTS = {"restricted", "closed"}
POSITIVE_VERDICTS = {"open"}


@dataclass(frozen=True)
class Evidence:
    family: str
    verdict: str
    observed_at: date | None = None
    source_url: str | None = None


@dataclass
class Score:
    total: float
    grade: str
    families_hit: int
    breakdown: dict[str, float] = field(default_factory=dict)
    hold_reason: str | None = None


def recency_weight(observed_at: date | None, *, today: date | None = None) -> float:
    """관측 시점이 오래될수록 지수적으로 감쇠. 시점 미상은 중간값으로 본다."""
    if observed_at is None:
        return 0.5
    today = today or date.today()
    age_years = (today - observed_at).days / 365.25
    if age_years <= 0:
        return 1.0
    return 0.5 ** (age_years / RECENCY_HALF_LIFE_YEARS)


def _is_recent_negative(ev: Evidence, today: date) -> bool:
    if ev.verdict not in NEGATIVE_VERDICTS or ev.observed_at is None:
        return False
    return (today - ev.observed_at).days <= RECENT_NEGATIVE_MONTHS * 30.44


def compute(
    evidence: list[Evidence],
    *,
    legal_status: str = "unknown",
    today: date | None = None,
) -> Score:
    """근거 목록으로 점수와 등급을 산정한다.

    `legal_status`는 인허가 업종에서 온 값으로 F1 배점을 결정한다:
    'clear'는 영업신고 업소(합법적 개방 가능), 'gray'는 집단급식소로만 신고된 곳.
    """
    today = today or date.today()
    breakdown: dict[str, float] = {}

    # F1 — 제도적 근거. 인허가 데이터는 매일 갱신되므로 감쇠시키지 않는다.
    if legal_status == "clear":
        breakdown[F_INSTITUTIONAL] = SCORE_LICENSE_CLEAR
    elif legal_status == "clear_addr":
        # 주소 대조는 건물 단위라 같은 건물 다른 업소와 매칭됐을 수 있다.
        # 상호명 직접 매칭보다 약한 근거이므로 절반만 준다.
        breakdown[F_INSTITUTIONAL] = SCORE_LICENSE_ADDR
    elif legal_status == "gray":
        breakdown[F_INSTITUTIONAL] = SCORE_LICENSE_GRAY

    # F2 — 위치. 구조적 사실이라 감쇠 없음. 개방 증거가 아니므로 배점이 낮다.
    if any(ev.family == F_LOCATION for ev in evidence):
        breakdown[F_LOCATION] = SCORE_LOCATION

    # F3 — 목격. 개별 근거를 최신성으로 가중한 뒤 로그로 포화시킨다.
    #      영상 10개보다 서로 다른 계열 2개가 강한 신호가 되도록.
    sightings = [
        ev for ev in evidence
        if ev.family == F_SIGHTING and ev.verdict in POSITIVE_VERDICTS
    ]
    if sightings:
        effective_n = sum(recency_weight(ev.observed_at, today=today) for ev in sightings)
        breakdown[F_SIGHTING] = min(
            SIGHTING_COEFF * math.log2(1 + effective_n), SIGHTING_CAP
        )

    # F4 — 기관 공식 고지.
    officials = [
        ev for ev in evidence
        if ev.family == F_OFFICIAL and ev.verdict in POSITIVE_VERDICTS
    ]
    if officials:
        best = max(recency_weight(ev.observed_at, today=today) for ev in officials)
        breakdown[F_OFFICIAL] = SCORE_OFFICIAL * best

    # 부정 근거 — 가장 신뢰도 높은(최신) 것 하나만 반영한다. 같은 폐쇄 사실을
    # 여러 곳이 언급했다고 두 배로 감점하면 안 되기 때문.
    negatives = [ev for ev in evidence if ev.verdict in NEGATIVE_VERDICTS]
    if negatives:
        worst = max(recency_weight(ev.observed_at, today=today) for ev in negatives)
        breakdown["negative"] = NEGATIVE_PENALTY * worst

    total = sum(breakdown.values())

    # 등급 A는 서로 다른 계열 2개 이상을 요구한다. F2(위치)는 개방 증거가
    # 아니므로 계열 수 집계에서 제외한다.
    families_hit = len(
        {k for k in breakdown if k in (F_INSTITUTIONAL, F_SIGHTING, F_OFFICIAL)}
    )

    hold_reason = None
    if any(_is_recent_negative(ev, today) for ev in negatives):
        hold_reason = f"최근 {RECENT_NEGATIVE_MONTHS}개월 내 부정 근거"
        grade = "hold"
    elif total < GRADE_C_MIN:
        grade = "hold"
    elif total >= GRADE_A_MIN and families_hit >= GRADE_A_MIN_FAMILIES:
        grade = "A"
    elif total >= GRADE_B_MIN:
        grade = "B"
    else:
        grade = "C"

    return Score(
        total=round(total, 3),
        grade=grade,
        families_hit=families_hit,
        breakdown={k: round(v, 3) for k, v in breakdown.items()},
        hold_reason=hold_reason,
    )


# --- DB 연동 ----------------------------------------------------------------

def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value[: len(fmt) + 2].strip(), fmt).date()
        except ValueError:
            continue
    return None


# 병합 그룹의 우선순위. 한 그룹에 인허가 레코드와 카카오 POI가 섞여 있으면
# 제도적 근거가 있는 쪽을 택한다.
_LEGAL_RANK = {"clear": 3, "clear_addr": 2, "gray": 1, "unknown": 0}


def _group_members(conn) -> dict[int, list[int]]:
    """대표 id -> 그룹 구성원 id 목록 (대표 자신 포함)."""
    groups: dict[int, list[int]] = {}
    for row in conn.execute(
        "SELECT id FROM venues WHERE suppressed = 0"
    ).fetchall():
        groups[row["id"]] = [row["id"]]

    for row in conn.execute(
        "SELECT venue_id, canonical_id FROM venue_links"
    ).fetchall():
        member, canonical = row["venue_id"], row["canonical_id"]
        groups.pop(member, None)
        if canonical in groups:
            groups[canonical].append(member)
    return groups


def score_all(conn) -> dict[str, int]:
    """venues 전체를 채점해 scores 테이블에 기록한다.

    병합된 그룹은 구성원의 근거를 합쳐서 본다. 카카오 POI(F2)와 인허가
    레코드(F1)가 따로 채점되면 교차검증의 의미가 사라지기 때문이다.
    """
    groups = _group_members(conn)
    marks_cache: dict[int, str] = {
        r["id"]: r["legal_status"]
        for r in conn.execute(
            "SELECT id, legal_status FROM venues WHERE suppressed = 0"
        ).fetchall()
    }

    counts: dict[str, int] = {}
    for canonical, members in groups.items():
        placeholders = ",".join("?" * len(members))
        ev_rows = conn.execute(
            f"""SELECT family, verdict, observed_at FROM evidence
                WHERE venue_id IN ({placeholders})""",
            members,
        ).fetchall()

        legal_status = max(
            (marks_cache.get(m, "unknown") for m in members),
            key=lambda s: _LEGAL_RANK.get(s, 0),
        )
        evidence = [
            Evidence(
                family=r["family"],
                verdict=r["verdict"],
                observed_at=_parse_date(r["observed_at"]),
            )
            for r in ev_rows
        ]
        result = compute(evidence, legal_status=legal_status)
        conn.execute(
            """INSERT INTO scores (venue_id, score, grade, families_hit, computed_at)
               VALUES (?, ?, ?, ?, datetime('now'))
               ON CONFLICT (venue_id) DO UPDATE SET
                 score = excluded.score, grade = excluded.grade,
                 families_hit = excluded.families_hit, computed_at = excluded.computed_at""",
            (canonical, result.total, result.grade, result.families_hit),
        )
        counts[result.grade] = counts.get(result.grade, 0) + 1

    # 대표가 아닌 구성원의 묵은 점수는 지운다.
    conn.execute(
        "DELETE FROM scores WHERE venue_id IN (SELECT venue_id FROM venue_links)"
    )
    conn.commit()
    return counts


if __name__ == "__main__":
    from ..db import connect

    conn = connect()
    counts = score_all(conn)
    print(json.dumps(counts, ensure_ascii=False, indent=2))
    conn.close()

"""주소 대조 테스트.

건물 단위 대조라 정밀도가 낮다는 점이 설계에 반영돼 있는지가 핵심.
"""

from __future__ import annotations

import pytest

from gunae_map.db import init
from gunae_map.match.license_lookup import SCHEMA, address_key, apply_to_venues
from gunae_map.score.confidence import (
    SCORE_LICENSE_ADDR,
    SCORE_LICENSE_CLEAR,
    compute,
)


# --- 주소 정규화 -------------------------------------------------------------

def test_sido_forms_normalise_together():
    """카카오는 '서울', 인허가는 '서울특별시'로 준다."""
    assert address_key("서울 중구 남대문로 109") == \
           address_key("서울특별시 중구 남대문로 109, 국제빌딩 지하1층 (다동)")


def test_building_detail_is_dropped():
    assert address_key("서울특별시 강서구 하늘길 112, 2층") == "서울 강서구 하늘길 112"


def test_parenthesised_detail_without_comma_is_dropped():
    """인천은 쉼표 없이 괄호로만 상세를 붙인다."""
    assert address_key("인천광역시 미추홀구 주안로104번길 12(2층 주안동)") == \
           address_key("인천 미추홀구 주안로104번길 12")


def test_comma_inside_parentheses_does_not_truncate():
    """괄호 안 쉼표에서 잘리면 '…34 (내수동' 같은 깨진 키가 남는다."""
    assert address_key("서울특별시 종로구 사직로8길 34 (내수동,경희궁의아침3단지 지하115~119호)") == \
           "서울 종로구 사직로8길 34"


def test_whitespace_collapsed():
    assert address_key("서울특별시  중구   남대문로 109") == "서울 중구 남대문로 109"


@pytest.mark.parametrize("bad", [None, "", "   ", ","])
def test_empty_address_yields_none(bad):
    assert address_key(bad) is None


def test_different_buildings_keep_different_keys():
    assert address_key("서울 중구 남대문로 109") != address_key("서울 중구 남대문로 110")


# --- 점수 차등: 약한 근거는 약하게 -------------------------------------------

def test_address_match_scores_lower_than_name_match():
    """건물 단위 대조는 상호명 직접 매칭보다 약한 근거다."""
    assert SCORE_LICENSE_ADDR < SCORE_LICENSE_CLEAR
    strong = compute([], legal_status="clear")
    weak = compute([], legal_status="clear_addr")
    assert weak.total < strong.total


def test_address_match_alone_does_not_reach_grade_b():
    """주소 정황만으로는 공개 기준(B)에 못 미쳐야 한다."""
    assert compute([], legal_status="clear_addr").grade != "B"


# --- 반영 --------------------------------------------------------------------

def seed_venue(conn, vid, addr, status="unknown"):
    conn.execute(
        """INSERT INTO venues (id, source, source_key, name, name_norm,
                               road_address, legal_status)
           VALUES (?, 'kakao_local', ?, '아무식당', '아무식당', ?, ?)""",
        (vid, f"p{vid}", addr, status),
    )
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = init(tmp_path / "t.db")
    c.executescript(SCHEMA)
    c.execute(
        """INSERT INTO license_index
           (addr_key, name, license_type, trade_state, full_address)
           VALUES ('서울 중구 남대문로 109', '어떤식당', '일반음식점', '영업/정상',
                   '서울특별시 중구 남대문로 109, 국제빌딩 지하1층')"""
    )
    c.commit()
    yield c
    c.close()


def test_address_only_match_is_weak(conn):
    """상호가 다르면 같은 건물 다른 업소일 수 있다 — 약한 근거."""
    seed_venue(conn, 1, "서울 중구 남대문로 109")  # 상호 '아무식당' ≠ '어떤식당'
    assert apply_to_venues(conn)["주소만 일치"] == 1
    row = conn.execute("SELECT legal_status, license_type FROM venues").fetchone()
    assert row["legal_status"] == "clear_addr"
    assert row["license_type"] == "일반음식점"


def test_name_and_address_match_is_strong(conn):
    """상호까지 같으면 그 업소 자신의 인허가로 본다 — 강한 근거."""
    conn.execute(
        """INSERT INTO venues (id, source, source_key, name, name_norm,
                               road_address, legal_status)
           VALUES (9, 'kakao_local', 'p9', '어떤식당', '어떤식당',
                   '서울 중구 남대문로 109', 'unknown')"""
    )
    conn.commit()
    assert apply_to_venues(conn)["상호+주소 일치"] == 1
    assert conn.execute(
        "SELECT legal_status FROM venues WHERE id=9").fetchone()[0] == "clear"


def test_floor_tier_is_recorded(conn):
    """인허가 상세주소의 층을 읽어 건물 내부 여부의 단서로 남긴다."""
    seed_venue(conn, 1, "서울 중구 남대문로 109")
    apply_to_venues(conn)
    assert conn.execute("SELECT floor_tier FROM venues").fetchone()[0] == "지하"


def test_unmatched_address_stays_unknown(conn):
    seed_venue(conn, 1, "서울 강남구 테헤란로 1")
    stats = apply_to_venues(conn)
    assert stats["상호+주소 일치"] == 0 and stats["주소만 일치"] == 0
    assert conn.execute("SELECT legal_status FROM venues").fetchone()[0] == "unknown"


def test_already_classified_venues_untouched(conn):
    """인허가 상호명으로 확정된 clear를 약한 근거로 덮어쓰면 안 된다."""
    seed_venue(conn, 1, "서울 중구 남대문로 109", status="clear")
    assert apply_to_venues(conn)["대상"] == 0
    assert conn.execute("SELECT legal_status FROM venues").fetchone()[0] == "clear"

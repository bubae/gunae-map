"""후보 판별·정규화·적재 로직 테스트.

네트워크를 쓰지 않는다. 서울 OpenAPI의 실제 응답 행 형태를 그대로 본뜬
합성 레코드로 필터와 DB 왕복을 검증한다.
"""

from __future__ import annotations

import pytest

from gunae_map.db import init
from gunae_map.ingest.seoul_localdata import UPSERT, is_cafeteria_candidate, to_venue
from gunae_map.match.normalize import normalize_name, tm_to_wgs84


def row(**overrides) -> dict:
    """서울 LOCALDATA 응답 행의 기본형. 값 우측 패딩까지 재현한다."""
    base = {
        "MGTNO": "3020000-101-2001-07985",
        "BPLCNM": "OO공사 구내식당",
        "TRDSTATENM": "영업/정상",
        "RDNWHLADDR": "서울특별시 용산구 한강대로 100",
        "SITEWHLADDR": "서울특별시 용산구 용산동2가 45-9",
        "UPTAENM": "한식",
        "SITETEL": "02-796-2255",
        "APVPERMYMD": "2001-05-23              ",
        "X": "198810.765919712    ",
        "Y": "448800.973307563    ",
    }
    base.update(overrides)
    return base


# --- 후보 판별 --------------------------------------------------------------

@pytest.mark.parametrize(
    "name",
    ["OO공사 구내식당", "한국전력 직원식당", "삼성전자 임직원식당",
     "시청 후생관", "우리은행 사내식당", "본사 카페테리아"],
)
def test_cafeteria_names_match(name):
    assert is_cafeteria_candidate(row(BPLCNM=name))


@pytest.mark.parametrize("name", ["김밥천국", "스타벅스 용산점", "할머니국밥"])
def test_ordinary_restaurants_rejected(name):
    assert not is_cafeteria_candidate(row(BPLCNM=name))


@pytest.mark.parametrize("name", ["행복 무료급식소", "노인 경로식당"])
def test_welfare_kitchens_excluded(name):
    """무료급식소는 구내식당이 아니다 — 이름에 '급식소'가 있어도 제외."""
    assert not is_cafeteria_candidate(row(BPLCNM=name))


@pytest.mark.parametrize("state", ["폐업", "휴업", "영업정지"])
def test_inactive_businesses_rejected(state):
    assert not is_cafeteria_candidate(row(TRDSTATENM=state))


# --- 정규화 -----------------------------------------------------------------

def test_normalize_strips_structural_noise():
    """층 정보는 지우되 지점 표기는 남긴다 — 지점명은 매장을 가르는 정보다."""
    assert normalize_name("OO공사 구내식당 (지상1층)") == "oo공사구내식당"
    assert normalize_name("OO공사 구내식당 본점") == "oo공사구내식당본점"


def test_normalize_handles_empty():
    assert normalize_name(None) == ""
    assert normalize_name("   ") == ""


def test_tm_conversion_lands_in_seoul():
    lng, lat = tm_to_wgs84("198810.765919712", "448800.973307563")
    assert 126.98 < lng < 126.99
    assert 37.54 < lat < 37.55


@pytest.mark.parametrize("x,y", [("", ""), (None, None), ("0", "0"), ("abc", "def")])
def test_bad_coords_return_none(x, y):
    assert tm_to_wgs84(x, y) is None


def test_out_of_bounds_coords_rejected():
    """부산 좌표를 서울 CRS로 넣으면 경계 밖이라 버려져야 한다."""
    assert tm_to_wgs84("1000000", "1000000") is None


# --- 매핑과 적재 ------------------------------------------------------------

def test_to_venue_maps_fields():
    venue = to_venue(row(), "일반음식점")
    assert venue["name"] == "OO공사 구내식당"
    assert venue["license_type"] == "일반음식점"
    assert venue["legal_status"] == "clear"
    assert venue["permit_date"] == "2001-05-23"  # 우측 패딩 제거
    assert venue["lat"] == pytest.approx(37.5414, abs=1e-3)


def test_to_venue_tolerates_missing_coords():
    venue = to_venue(row(X="", Y=""), "휴게음식점")
    assert venue["lat"] is None and venue["lng"] is None


def test_upsert_is_idempotent(tmp_path):
    conn = init(tmp_path / "t.db")
    venue = to_venue(row(), "일반음식점")

    conn.execute(UPSERT, venue)
    conn.execute(UPSERT, venue)  # 재실행해도 중복 행이 생기면 안 된다
    conn.commit()

    assert conn.execute("SELECT COUNT(*) FROM venues").fetchone()[0] == 1
    conn.close()


def test_upsert_refreshes_changed_fields(tmp_path):
    conn = init(tmp_path / "t.db")
    conn.execute(UPSERT, to_venue(row(), "일반음식점"))
    conn.execute(UPSERT, to_venue(row(TRDSTATENM="폐업"), "일반음식점"))
    conn.commit()

    state = conn.execute("SELECT trade_state FROM venues").fetchone()[0]
    assert state == "폐업"
    conn.close()


# --- 정규화 회귀: 실데이터에서 발견된 오병합 ---------------------------------

def test_directional_suffix_is_preserved():
    """김포공항 웰리앤카페테리아 동편/서편이 같은 이름이 되면 안 된다.

    실데이터 M1에서 이 둘이 하나로 병합되어 발견된 버그.
    """
    east = normalize_name("웰리앤카페테리아(동편)")
    west = normalize_name("웰리앤카페테리아(서편)")
    assert east != west


def test_branch_name_in_parens_is_preserved():
    assert normalize_name("OO식당(강남)") != normalize_name("OO식당(홍대)")


@pytest.mark.parametrize(
    "raw",
    ["OO구내식당(1층)", "OO구내식당(지하1층)", "OO구내식당(지상1층)", "OO구내식당(203호)"],
)
def test_floor_and_unit_parens_are_stripped(raw):
    """층·호수는 위치를 식별하지 않으므로 제거해야 한다."""
    assert normalize_name(raw) == "oo구내식당"


def test_corporate_suffixes_still_stripped():
    assert normalize_name("주식회사 OO 구내식당") == normalize_name("OO 구내식당")

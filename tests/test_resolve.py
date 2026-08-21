"""엔티티 해소 테스트.

가장 위험한 오류는 서로 다른 건물의 "구내식당"들이 상호명이 같다는 이유로
하나로 뭉치는 것이다. 오병합 케이스를 명시적으로 검증한다.
"""

from __future__ import annotations

import pytest

from gunae_map.match.resolve import build_links, haversine_m, same_venue

# 서울시청(126.978, 37.566) 근방 좌표로 구성한다.
CITY_HALL = (37.5665, 126.9780)


def venue(vid: int, name_norm: str, lat=None, lng=None, road=None, jibun=None,
          name: str | None = None) -> dict:
    return {
        "id": vid,
        "name": name if name is not None else name_norm,
        "name_norm": name_norm,
        "lat": lat,
        "lng": lng,
        "road_address": road,
        "jibun_address": jibun,
    }


def offset(meters_north: float, meters_east: float) -> tuple[float, float]:
    lat = CITY_HALL[0] + meters_north / 111_320
    lng = CITY_HALL[1] + meters_east / (111_320 * 0.7934)  # cos(37.57°)
    return lat, lng


# --- 거리 계산 ---------------------------------------------------------------

def test_haversine_matches_known_offset():
    lat, lng = offset(100, 0)
    assert haversine_m(*CITY_HALL, lat, lng) == pytest.approx(100, abs=2)


# --- 병합해야 하는 경우 -------------------------------------------------------

def test_same_building_different_license_types_merge():
    """같은 구내식당이 일반음식점·휴게음식점으로 각각 신고된 경우."""
    a = venue(1, "서울시청구내식당", *CITY_HALL)
    b = venue(2, "서울시청구내식당", *offset(10, 10))
    assert same_venue(a, b)


def test_minor_name_variation_merges():
    a = venue(1, "한국전력공사구내식당", *CITY_HALL)
    b = venue(2, "한국전력공사구내식당지하1층", *offset(5, 5))
    assert same_venue(a, b)


def test_no_coords_but_identical_address_merges():
    a = venue(1, "oo공사구내식당", road="서울특별시 중구 세종대로 110")
    b = venue(2, "oo공사구내식당", road="서울특별시 중구 세종대로 110")
    assert same_venue(a, b)


# --- 병합하면 안 되는 경우 (오병합 방지) --------------------------------------

def test_same_name_far_apart_does_not_merge():
    """다른 건물의 동명 구내식당은 절대 묶이면 안 된다."""
    a = venue(1, "구내식당", *CITY_HALL)
    b = venue(2, "구내식당", *offset(5000, 0))
    assert not same_venue(a, b)


def test_just_beyond_threshold_does_not_merge():
    a = venue(1, "구내식당", *CITY_HALL)
    b = venue(2, "구내식당", *offset(150, 0))
    assert not same_venue(a, b)


def test_different_names_same_building_do_not_merge():
    """한 건물에 구내식당과 별개 카페가 있을 수 있다."""
    a = venue(1, "서울시청구내식당", *CITY_HALL)
    b = venue(2, "스타벅스시청점", *offset(5, 5))
    assert not same_venue(a, b)


def test_no_coords_different_address_does_not_merge():
    a = venue(1, "구내식당", road="서울특별시 중구 세종대로 110")
    b = venue(2, "구내식당", road="서울특별시 강남구 테헤란로 1")
    assert not same_venue(a, b)


def test_no_coords_no_address_does_not_merge():
    """식별 정보가 없으면 묶지 않는다 — 보수적으로."""
    assert not same_venue(venue(1, "구내식당"), venue(2, "구내식당"))


# --- 그룹 구성 ---------------------------------------------------------------

def test_transitive_merge_forms_one_group():
    """A~B, B~C면 A,B,C가 한 그룹이 된다."""
    rows = [
        venue(1, "oo공사구내식당", *CITY_HALL),
        venue(2, "oo공사구내식당", *offset(60, 0)),
        venue(3, "oo공사구내식당", *offset(120, 0)),
    ]
    links = build_links(rows)
    # 1-2(60m), 2-3(60m)은 각각 100m 이내 → 전이적으로 한 그룹
    assert links == {2: 1, 3: 1}


def test_canonical_is_lowest_id():
    rows = [
        venue(7, "구내식당a", *CITY_HALL),
        venue(3, "구내식당a", *offset(10, 0)),
        venue(9, "구내식당a", *offset(20, 0)),
    ]
    assert set(build_links(rows).values()) == {3}


def test_grid_blocking_finds_pairs_across_cell_boundary():
    """격자 경계를 사이에 둔 두 레코드도 찾아야 한다."""
    # 위도 0.001° 격자 경계에 걸치도록 배치
    a = venue(1, "구내식당b", 37.5669995, 126.9780)
    b = venue(2, "구내식당b", 37.5670005, 126.9780)
    assert build_links([a, b]) == {2: 1}


def test_unrelated_venues_produce_no_links():
    rows = [
        venue(1, "가구내식당", *CITY_HALL),
        venue(2, "나구내식당", *offset(3000, 0)),
        venue(3, "다구내식당", *offset(6000, 0)),
    ]
    assert build_links(rows) == {}


# --- 위치 구분 표지 (실데이터 회귀) ------------------------------------------

def test_directional_wings_do_not_merge():
    """김포공항 웰리앤카페테리아 동편/서편 — 유사도 95%지만 별개 매장."""
    a = venue(1, "웰리앤카페테리아동편", *CITY_HALL, name="웰리앤카페테리아(동편)")
    b = venue(2, "웰리앤카페테리아서편", *offset(10, 10), name="웰리앤카페테리아(서편)")
    assert not same_venue(a, b)
    assert build_links([a, b]) == {}


def test_numbered_branches_do_not_merge():
    a = venue(1, "프리미엄직원식당8호점", *CITY_HALL, name="프리미엄 직원식당 8호점")
    b = venue(2, "프리미엄직원식당9호점", *offset(10, 0), name="프리미엄 직원식당 9호점")
    assert not same_venue(a, b)


def test_annex_vs_main_building_do_not_merge():
    a = venue(1, "oo공사구내식당본관", *CITY_HALL, name="OO공사 구내식당 본관")
    b = venue(2, "oo공사구내식당별관", *offset(20, 0), name="OO공사 구내식당 별관")
    assert not same_venue(a, b)


def test_marker_on_one_side_only_still_merges():
    """한쪽에만 표지가 있으면 같은 곳의 표기 차이일 수 있으므로 막지 않는다."""
    a = venue(1, "oo구내식당", *CITY_HALL, name="OO 구내식당")
    b = venue(2, "oo구내식당본관", *offset(10, 0), name="OO 구내식당 본관")
    assert same_venue(a, b)

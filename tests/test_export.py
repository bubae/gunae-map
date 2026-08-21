"""내보내기 테스트 — 법적 가드레일 강제 여부가 핵심."""

from __future__ import annotations

import csv
import json

import pytest

from gunae_map.db import init
from gunae_map.export.geojson import (
    GRAY_WARNING,
    ExportError,
    collect,
    to_csv,
    to_geojson,
)


def seed(conn, *, vid: int, name: str, legal_status: str, grade: str,
         score: float, lat=37.5665, lng=126.978, linked_to: int | None = None,
         suppressed: int = 0) -> None:
    conn.execute(
        """INSERT INTO venues (id, source, source_key, name, name_norm, road_address,
                               lat, lng, license_type, legal_status, suppressed)
           VALUES (?, 'test', ?, ?, ?, '서울특별시 중구 세종대로 110',
                   ?, ?, '일반음식점', ?, ?)""",
        (vid, f"key-{vid}", name, name, lat, lng, legal_status, suppressed),
    )
    conn.execute(
        "INSERT INTO scores (venue_id, score, grade, families_hit) VALUES (?,?,?,2)",
        (vid, score, grade),
    )
    if linked_to is not None:
        conn.execute(
            "INSERT INTO venue_links (venue_id, canonical_id) VALUES (?,?)",
            (vid, linked_to),
        )
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = init(tmp_path / "t.db")
    yield c
    c.close()


# --- 법적 가드레일 -----------------------------------------------------------

def test_gray_venue_always_carries_warning(conn):
    seed(conn, vid=1, name="시청 구내식당", legal_status="gray", grade="B", score=4.0)
    rows = collect(conn, "B")
    assert rows[0]["notice"] == GRAY_WARNING


def test_clear_venue_gets_general_notice(conn):
    seed(conn, vid=1, name="OO빌딩 구내식당", legal_status="clear", grade="B", score=4.0)
    rows = collect(conn, "B")
    assert rows[0]["notice"] and rows[0]["notice"] != GRAY_WARNING


def test_geojson_refuses_gray_without_notice(conn):
    """경고 문구를 지운 채 내보내려 하면 실패해야 한다."""
    seed(conn, vid=1, name="시청 구내식당", legal_status="gray", grade="B", score=4.0)
    rows = collect(conn, "B")
    rows[0]["notice"] = ""
    with pytest.raises(ExportError, match="경고 문구"):
        to_geojson(rows)


def test_notice_reaches_geojson_properties(conn):
    seed(conn, vid=1, name="시청 구내식당", legal_status="gray", grade="A", score=7.0)
    feature = to_geojson(collect(conn, "A"))["features"][0]
    assert feature["properties"]["notice"] == GRAY_WARNING
    assert feature["properties"]["legal_status"] == "gray"


# --- 필터링 ------------------------------------------------------------------

def test_min_grade_filters_lower_grades(conn):
    seed(conn, vid=1, name="A식당", legal_status="clear", grade="A", score=7.0)
    seed(conn, vid=2, name="B식당", legal_status="clear", grade="B", score=4.0)
    seed(conn, vid=3, name="C식당", legal_status="clear", grade="C", score=2.0)

    assert {r["name"] for r in collect(conn, "A")} == {"A식당"}
    assert {r["name"] for r in collect(conn, "B")} == {"A식당", "B식당"}
    assert len(collect(conn, "C")) == 3


def test_held_venues_excluded_below_threshold(conn):
    seed(conn, vid=1, name="보류식당", legal_status="clear", grade="hold", score=0.5)
    assert collect(conn, "C") == []


def test_suppressed_venue_never_exported(conn):
    """기관 삭제 요청 대응 — suppressed는 등급과 무관하게 제외."""
    seed(conn, vid=1, name="삭제요청식당", legal_status="clear", grade="A",
         score=9.0, suppressed=1)
    assert collect(conn, "A") == []


def test_merged_duplicate_not_exported_twice(conn):
    """중복 병합된 레코드는 대표만 내보낸다."""
    seed(conn, vid=1, name="OO공사 구내식당", legal_status="clear", grade="A", score=7.0)
    seed(conn, vid=2, name="OO공사 구내식당", legal_status="clear", grade="A",
         score=7.0, linked_to=1)
    rows = collect(conn, "A")
    assert [r["id"] for r in rows] == [1]


def test_venue_without_coords_excluded(conn):
    seed(conn, vid=1, name="좌표없는식당", legal_status="clear", grade="A",
         score=7.0, lat=None, lng=None)
    assert collect(conn, "A") == []


def test_rows_sorted_by_score_desc(conn):
    seed(conn, vid=1, name="낮은점수", legal_status="clear", grade="B", score=3.5)
    seed(conn, vid=2, name="높은점수", legal_status="clear", grade="A", score=8.0)
    assert [r["name"] for r in collect(conn, "B")] == ["높은점수", "낮은점수"]


def test_unknown_grade_rejected(conn):
    with pytest.raises(ExportError):
        collect(conn, "Z")


# --- 출력 형식 ---------------------------------------------------------------

def test_geojson_shape_is_valid(conn):
    seed(conn, vid=1, name="테스트식당", legal_status="clear", grade="A", score=7.0)
    doc = to_geojson(collect(conn, "A"))
    assert doc["type"] == "FeatureCollection"
    geom = doc["features"][0]["geometry"]
    assert geom["type"] == "Point"
    assert geom["coordinates"] == [126.978, 37.5665]  # GeoJSON은 [lng, lat]
    json.dumps(doc)  # 직렬화 가능해야 한다


def test_csv_includes_notice_column(conn, tmp_path):
    seed(conn, vid=1, name="시청 구내식당", legal_status="gray", grade="B", score=4.0)
    out = tmp_path / "out.csv"
    to_csv(collect(conn, "B"), out)

    with out.open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["notice"] == GRAY_WARNING
    assert rows[0]["name"] == "시청 구내식당"

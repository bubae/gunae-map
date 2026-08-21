"""검증된 후보를 GeoJSON / CSV로 내보낸다.

법적 가드레일: 집단급식소로만 신고된 곳(legal_status='gray')은 경고 문구 없이
내보낼 수 없다. 문구 부착을 호출자 재량이 아니라 코드로 강제한다.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from ..config import PROJECT_ROOT
from ..db import connect

GRAY_WARNING = (
    "집단급식소로 신고된 곳입니다. 외부인 이용은 기관 사정으로 언제든 "
    "제한될 수 있으니 방문 전 반드시 확인하세요."
)
GENERAL_NOTICE = "방문 전 운영 여부와 외부인 이용 가능 여부를 확인하세요."

GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "hold": 3}


class ExportError(RuntimeError):
    pass


QUERY = """
SELECT v.id, v.name, v.road_address, v.jibun_address, v.lat, v.lng,
       v.license_type, v.business_type, v.tel, v.legal_status,
       v.venue_kind, v.floor_tier,
       s.score, s.grade, s.families_hit
FROM venues v
JOIN scores s ON s.venue_id = v.id
LEFT JOIN venue_links l ON l.venue_id = v.id
WHERE v.suppressed = 0
  AND l.venue_id IS NULL          -- 중복 병합된 레코드는 대표만 내보낸다
  AND v.lat IS NOT NULL
ORDER BY s.score DESC
"""


ADDR_MATCH_NOTICE = (
    "같은 주소에 영업신고 업소가 있다는 정황만 확인했습니다. "
    "이 식당 자체의 신고 여부는 미확인이니 방문 전 확인하세요."
)
BUFFET_NOTICE = (
    "카카오 분류상 구내식당이 아니라 한식뷔페입니다. "
    "건물 내부 여부로 추정해 포함했으니 성격이 다를 수 있습니다."
)


DRIVER_NOTICE = (
    "기사식당입니다. 구내식당이 아니라 일반 상업식당이며 "
    "누구나 이용할 수 있지만 성격이 다릅니다."
)


def _notice(legal_status: str, venue_kind: str = "cafeteria") -> str:
    """법적 상태와 종류에 맞는 고지 문구. gray는 반드시 경고가 붙는다."""
    if legal_status == "gray":
        return GRAY_WARNING
    if venue_kind == "buffet":
        return BUFFET_NOTICE
    if venue_kind == "driver":
        return DRIVER_NOTICE
    if legal_status == "clear_addr":
        return ADDR_MATCH_NOTICE
    return GENERAL_NOTICE


def collect(conn, min_grade: str) -> list[dict]:
    if min_grade not in GRADE_ORDER:
        raise ExportError(f"알 수 없는 등급: {min_grade}")
    threshold = GRADE_ORDER[min_grade]

    rows = []
    for r in conn.execute(QUERY).fetchall():
        if GRADE_ORDER.get(r["grade"], 99) > threshold:
            continue
        row = dict(r)
        row["notice"] = _notice(row["legal_status"], row["venue_kind"] or "cafeteria")
        rows.append(row)
    return rows


def to_geojson(rows: list[dict]) -> dict:
    features = []
    for r in rows:
        if r["legal_status"] == "gray" and not r.get("notice"):
            raise ExportError(f"gray 항목에 경고 문구가 없습니다: venue {r['id']}")
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["lng"], r["lat"]]},
                "properties": {
                    "name": r["name"],
                    "address": r["road_address"] or r["jibun_address"],
                    "tel": r["tel"],
                    "license_type": r["license_type"],
                    "business_type": r["business_type"],
                    "grade": r["grade"],
                    "score": r["score"],
                    "families_hit": r["families_hit"],
                    "legal_status": r["legal_status"],
                    "venue_kind": r["venue_kind"] or "cafeteria",
                    "floor_tier": r["floor_tier"],
                    "notice": r["notice"],
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


def build_doc(conn, min_grade: str) -> dict:
    """뷰어가 그대로 읽는 GeoJSON. 표↔마커 연결에 쓰는 id를 함께 넣는다.

    로컬 서버(viewer)와 정적 사이트(site) 양쪽이 같은 문서를 써야 하므로
    id 주입을 호출자에 맡기지 않고 여기서 한다.
    """
    rows = collect(conn, min_grade)
    doc = to_geojson(rows)
    for feature, row in zip(doc["features"], rows):
        feature["properties"]["id"] = row["id"]
    return doc


CSV_COLUMNS = [
    "grade", "score", "venue_kind", "floor_tier", "name", "road_address", "lat", "lng",
    "license_type", "business_type", "tel", "legal_status", "notice",
]


def to_csv(rows: list[dict], path: Path) -> None:
    """카카오맵 즐겨찾기 수동 등록용 체크리스트.

    즐겨찾기는 공개 API가 없어 등록이 수동이다. 사람이 위에서부터 하나씩
    옮겨 담을 수 있도록 점수 내림차순으로 정렬해 둔다.
    """
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="검증된 후보 내보내기")
    parser.add_argument("--min-grade", default="B", choices=list(GRADE_ORDER))
    parser.add_argument("--out-dir", type=Path, default=PROJECT_ROOT / "data" / "export")
    args = parser.parse_args()

    conn = connect()
    try:
        rows = collect(conn, args.min_grade)
    finally:
        conn.close()

    if not rows:
        print(f"{args.min_grade} 등급 이상 항목이 없습니다.", file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    geo_path = args.out_dir / f"gunae_{args.min_grade}.geojson"
    csv_path = args.out_dir / f"gunae_{args.min_grade}.csv"

    geo_path.write_text(
        json.dumps(to_geojson(rows), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    to_csv(rows, csv_path)

    by_grade: dict[str, int] = {}
    for r in rows:
        by_grade[r["grade"]] = by_grade.get(r["grade"], 0) + 1
    gray = sum(1 for r in rows if r["legal_status"] == "gray")

    print(f"=== {args.min_grade} 등급 이상 {len(rows):,}건 내보냄 ===")
    for grade in sorted(by_grade, key=lambda g: GRADE_ORDER[g]):
        print(f"  {grade:5} {by_grade[grade]:,}건")
    if gray:
        print(f"  (회색지대 {gray:,}건 — 경고 문구 부착됨)")
    print(f"  {geo_path}")
    print(f"  {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""카카오 로컬 API — 구내식당 POI 발굴과 좌표 보정 (F2).

인허가 상호명 정규식은 재현율이 낮다. 회사명만 걸어놓은 구내식당은 못 잡는다.
카카오는 `음식점 > 구내식당`이라는 **전용 카테고리**를 갖고 있어서, 상호명과
무관하게 실제 구내식당을 뽑아낼 수 있다. 이게 재현율을 메우는 주된 수단이다.

쿼터가 아니라 **응답 상한**이 제약이다. 한 쿼리로 볼 수 있는 문서는
`pageable_count` 최대 45건뿐이다(전국 total_count가 1,034여도 마찬가지).
그래서 서울을 격자로 쪼개 각 칸을 따로 검색하고, 45건으로 포화된 칸은
반경을 반으로 줄여 재귀적으로 다시 판다.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from typing import Callable, NamedTuple

import requests

from ..config import get_key
from ..db import connect
from ..match.normalize import clean, normalize_name

KEYWORD_URL = "https://dapi.kakao.com/v2/local/search/keyword.json"
ADDRESS_URL = "https://dapi.kakao.com/v2/local/search/address.json"

PAGE_SIZE = 15
MAX_PAGEABLE = 45  # 카카오가 한 쿼리로 내주는 문서 수 상한
MAX_PAGE = MAX_PAGEABLE // PAGE_SIZE

# 카카오가 붙이는 구내식당 카테고리. 이 값과 정확히 일치하는 것만 취한다.
CAFETERIA_CATEGORY = "음식점 > 구내식당"

# 인접 카테고리. 상호에 "구내식당"이 없고 카카오도 구내식당으로 분류하지 않지만,
# 건물 지하·중층에 있는 것들은 사실상 구내식당으로 기능한다. 성격이 다르므로
# venue_kind='buffet'으로 따로 표시해 뷰어에서 구분할 수 있게 한다.
BUFFET_CATEGORY_SUFFIX = "한식뷔페"

# 기사식당도 전용 카테고리가 있다. 엄밀히는 구내식당이 아니라 완전한 상업식당이지만
# 저가 백반이라는 점에서 뷔페와 성격이 겹친다. 같은 이유로 섞지 않고 따로 표시한다.
DRIVER_CATEGORY = "음식점 > 기사식당"

# 지역 경계 (min_lng, min_lat, max_lng, max_lat). 약간 여유를 둔다.
# 경기도는 면적이 서울의 17배라 격자 칸이 훨씬 많다 — 빈 칸은 1콜로 끝나므로
# 호출 수는 대략 칸 수에 비례한다.
REGIONS = {
    "서울": (126.76, 37.42, 127.19, 37.71),
    "인천": (126.37, 37.30, 126.81, 37.61),   # 옹진군 도서는 제외
    "경기": (126.37, 36.89, 127.87, 38.30),
}
SEOUL_BOUNDS = REGIONS["서울"]  # 하위 호환

INITIAL_RADIUS_M = 2000
MIN_RADIUS_M = 250  # 이보다 더 쪼개도 의미 없다
GRID_STEP_M = 2500  # 반경 2km 원들이 살짝 겹치도록

# 검색어는 넓게, 카테고리 필터는 그대로. 상호에 "구내식당"이 없는 곳을 물어오되
# 카카오가 구내식당으로 분류한 것만 취하므로 정밀도는 유지된다.
#
# 위탁급식 운영사 이름이 특히 잘 듣는다 — 실제 상호가 "삼성웰스토리 군인공제회",
# "아워홈 서울역빌딩 중구점"처럼 등록돼 있어 이름 매칭으로는 잡히지 않는다.
# 아래 목록은 표본 8개 지점에서 구내식당 카테고리를 실제로 물어온 것들이다.
SEARCH_KEYWORDS = [
    # 직접 지칭
    "구내식당", "직원식당", "임직원식당", "사내식당", "카페테리아",
    # 형태 지칭 — 상호에 구내식당이 없는 경우
    "백반뷔페", "뷔페식당",
    # 위탁급식 운영사
    "아워홈", "삼성웰스토리", "현대그린푸드", "CJ프레시웨이", "신세계푸드",
    "풀무원푸드앤컬처", "동원홈푸드", "한화푸드테크",
]

_M_PER_DEG_LAT = 111_320.0


def _m_per_deg_lng(lat: float) -> float:
    import math
    return 111_320.0 * math.cos(math.radians(lat))


class KakaoClient:
    def __init__(self, rest_key: str) -> None:
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"KakaoAK {rest_key}"
        self.calls = 0

    def _get(self, url: str, params: dict) -> dict:
        for attempt in range(4):
            resp = self.session.get(url, params=params, timeout=25)
            self.calls += 1
            if resp.status_code == 429:
                time.sleep(3 * (attempt + 1))
                continue
            if resp.status_code >= 500:
                time.sleep(2 * (attempt + 1))
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError(f"카카오 API 재시도 실패: {url} {params}")

    def geocode(self, address: str) -> tuple[float, float] | None:
        data = self._get(ADDRESS_URL, {"query": address, "size": 1})
        docs = data.get("documents") or []
        if not docs:
            return None
        return float(docs[0]["x"]), float(docs[0]["y"])

    def search_circle(self, query: str, lng: float, lat: float, radius: int) -> tuple[list[dict], bool]:
        """원 하나를 훑는다. (문서들, 포화여부)를 돌려준다.

        포화 = pageable_count가 상한에 닿음 = 이 원 안에 더 있는데 못 봄.
        """
        docs: list[dict] = []
        saturated = False

        for page in range(1, MAX_PAGE + 1):
            data = self._get(
                KEYWORD_URL,
                {
                    "query": query,
                    "x": lng,
                    "y": lat,
                    "radius": radius,
                    "size": PAGE_SIZE,
                    "page": page,
                },
            )
            meta = data.get("meta") or {}
            if page == 1:
                saturated = (meta.get("pageable_count") or 0) >= MAX_PAGEABLE
            docs.extend(data.get("documents") or [])
            if meta.get("is_end", True):
                break
            time.sleep(0.03)

        return docs, saturated


def is_cafeteria_poi(place: dict) -> bool:
    """카카오가 구내식당으로 분류한 것만 취한다."""
    return (place.get("category_name") or "").strip() == CAFETERIA_CATEGORY


def is_buffet_poi(place: dict) -> bool:
    return (place.get("category_name") or "").strip().endswith(BUFFET_CATEGORY_SUFFIX)


def is_driver_poi(place: dict) -> bool:
    return (place.get("category_name") or "").strip() == DRIVER_CATEGORY


class KindSpec(NamedTuple):
    label: str                        # 사람이 읽는 이름
    accept: Callable[[dict], bool]    # 카테고리 판정
    keywords: list[str]               # 격자 검색에 쓸 검색어
    business_type: str                # venues.business_type에 기록할 값


# 발굴 대상 종류. 종류마다 카테고리·검색어가 다를 뿐 발굴 로직은 같으므로
# 분기 대신 표로 둔다. 새 종류는 여기 한 줄만 추가하면 된다.
KINDS: dict[str, KindSpec] = {
    "cafeteria": KindSpec("구내식당", is_cafeteria_poi, ["구내식당"], "구내식당"),
    "buffet": KindSpec("한식뷔페", is_buffet_poi, ["한식뷔페"], "한식뷔페"),
    "driver": KindSpec("기사식당", is_driver_poi, ["기사식당"], "기사식당"),
}


# 인허가 상세주소에서 층을 읽어 입지를 분류한다. 지하·중층은 건물 내부라
# 구내식당일 가능성이 높고, 1층은 노면 식당일 가능성이 높다.
_UNDERGROUND_RE = re.compile(r"지하\s*\d*\s*층|\bB\d")
_UPPER_FLOOR_RE = re.compile(r"\b([2-9]|[1-9]\d)\s*층")
_FIRST_FLOOR_RE = re.compile(r"\b1\s*층|지층")


def floor_tier(full_address: str | None) -> str:
    if not full_address:
        return "미상"
    if _UNDERGROUND_RE.search(full_address):
        return "지하"
    if _UPPER_FLOOR_RE.search(full_address):
        return "2층이상"
    if _FIRST_FLOOR_RE.search(full_address):
        return "1층"
    return "미상"


def _grid(bounds: tuple[float, float, float, float],
          step_m: float = GRID_STEP_M) -> list[tuple[float, float]]:
    min_lng, min_lat, max_lng, max_lat = bounds
    points: list[tuple[float, float]] = []
    lat = min_lat
    while lat <= max_lat:
        step_lng = step_m / _m_per_deg_lng(lat)
        lng = min_lng
        while lng <= max_lng:
            points.append((lng, lat))
            lng += step_lng
        lat += step_m / _M_PER_DEG_LAT
    return points


BUFFET_KEYWORDS = KINDS["buffet"].keywords  # 하위 호환


def _seoul_grid(step_m: float = GRID_STEP_M) -> list[tuple[float, float]]:
    return _grid(REGIONS["서울"], step_m)


def discover(client: KakaoClient, keywords: list[str],
             *, kind: str = "cafeteria", region: str = "서울") -> dict[str, dict]:
    """지역 전역을 격자로 훑어 POI를 모은다. place_id로 중복 제거.

    kind는 KINDS의 키다. 각 종류는 자기 카테고리에 정확히 맞는 것만 취하며,
    성격이 다르므로 섞지 않고 venue_kind로 구분해 저장한다.
    """
    accept = KINDS[kind].accept
    found: dict[str, dict] = {}
    grid = _grid(REGIONS[region])
    print(f"  [{region}] 격자 {len(grid)}칸 × 키워드 {len(keywords)}개", file=sys.stderr)

    def probe(query: str, lng: float, lat: float, radius: int, depth: int = 0) -> None:
        docs, saturated = client.search_circle(query, lng, lat, radius)
        for place in docs:
            if accept(place):
                found[place["id"]] = place

        # 포화된 칸은 반경을 반으로 줄여 4분할 재탐색한다.
        if saturated and radius > MIN_RADIUS_M and depth < 4:
            half = radius // 2
            offset_lat = half / _M_PER_DEG_LAT
            offset_lng = half / _m_per_deg_lng(lat)
            for dx in (-1, 1):
                for dy in (-1, 1):
                    probe(query, lng + dx * offset_lng, lat + dy * offset_lat, half, depth + 1)

    for keyword in keywords:
        before = len(found)
        for i, (lng, lat) in enumerate(grid, 1):
            probe(keyword, lng, lat, INITIAL_RADIUS_M)
            if i % 25 == 0:
                print(
                    f"    '{keyword}' {i}/{len(grid)}칸 · 누적 POI {len(found):,} "
                    f"· 호출 {client.calls:,}",
                    file=sys.stderr,
                )
        print(f"  '{keyword}' → 신규 {len(found)-before:,} (누적 {len(found):,})",
              file=sys.stderr)

    return found


UPSERT_POI = """
INSERT INTO venues (source, source_key, name, name_norm, road_address, jibun_address,
                    lat, lng, license_type, business_type, tel, legal_status,
                    kakao_place_id, venue_kind)
VALUES ('kakao_local', :place_id, :name, :name_norm, :road_address, :jibun_address,
        :lat, :lng, NULL, :business_type, :tel, 'unknown', :place_id, :venue_kind)
ON CONFLICT (source, source_key) DO UPDATE SET
    name = excluded.name, name_norm = excluded.name_norm,
    road_address = excluded.road_address, lat = excluded.lat, lng = excluded.lng,
    venue_kind = excluded.venue_kind
"""


def store(conn, places: dict[str, dict], *, kind: str = "cafeteria") -> tuple[int, int]:
    """발굴한 POI를 저장한다. 기존 인허가 후보와 겹치면 place_id만 붙인다.

    인허가에 없는 POI는 legal_status='unknown'으로 들어간다. F2만으로는 등급이
    안 나오므로 그대로는 공개되지 않고, 근거 수집 대상으로만 쓰인다.
    """
    existing = {
        normalize_name(r["name"]): r["id"]
        for r in conn.execute(
            "SELECT id, name FROM venues WHERE source = 'seoul_localdata'"
        ).fetchall()
    }

    linked = added = 0
    for place in places.values():
        name = clean(place.get("place_name")) or ""
        norm = normalize_name(name)
        venue_id = existing.get(norm)

        if venue_id is not None:
            conn.execute(
                "UPDATE venues SET kakao_place_id = ? WHERE id = ?",
                (place["id"], venue_id),
            )
            linked += 1
        else:
            conn.execute(
                UPSERT_POI,
                {
                    "place_id": place["id"],
                    "name": name,
                    "name_norm": norm,
                    "road_address": clean(place.get("road_address_name")),
                    "jibun_address": clean(place.get("address_name")),
                    "lat": float(place["y"]),
                    "lng": float(place["x"]),
                    "tel": clean(place.get("phone")),
                    "business_type": KINDS[kind].business_type,
                    "venue_kind": kind,
                },
            )
            venue_id = conn.execute(
                "SELECT id FROM venues WHERE source='kakao_local' AND source_key=?",
                (place["id"],),
            ).fetchone()["id"]
            added += 1

        conn.execute(
            """INSERT INTO evidence (venue_id, family, source_url, verdict, quote)
               VALUES (?, 'F2', ?, 'open', ?)""",
            (venue_id, place.get("place_url"), place.get("road_address_name") or ""),
        )

    conn.commit()
    return linked, added


def backfill_coords(client: KakaoClient, conn, limit: int | None) -> int:
    sql = """SELECT id, road_address, jibun_address FROM venues
             WHERE lat IS NULL AND (road_address IS NOT NULL OR jibun_address IS NOT NULL)
               AND suppressed = 0"""
    if limit:
        sql += f" LIMIT {int(limit)}"

    filled = 0
    for row in conn.execute(sql).fetchall():
        address = row["road_address"] or row["jibun_address"]
        try:
            coords = client.geocode(address)
        except (requests.HTTPError, RuntimeError) as exc:
            print(f"  지오코딩 실패({row['id']}): {exc}", file=sys.stderr)
            continue
        if not coords:
            continue
        conn.execute(
            "UPDATE venues SET lng = ?, lat = ? WHERE id = ?",
            (coords[0], coords[1], row["id"]),
        )
        filled += 1
        time.sleep(0.03)

    conn.commit()
    return filled


def main() -> int:
    parser = argparse.ArgumentParser(description="카카오 로컬 POI 발굴·좌표 보정")
    parser.add_argument("--geocode", action="store_true", help="좌표 없는 후보 보정")
    parser.add_argument("--kind", action="append", choices=list(KINDS),
                        help="발굴할 종류 (반복 지정 가능). venue_kind로 구분 저장된다.")
    parser.add_argument("--discover", action="store_true",
                        help="--kind cafeteria 와 같음")
    parser.add_argument("--discover-buffet", action="store_true",
                        help="--kind buffet 과 같음")
    parser.add_argument("--keyword", action="append", choices=SEARCH_KEYWORDS,
                        help="발굴에 쓸 키워드 (기본: 전부)")
    parser.add_argument("--region", action="append", choices=list(REGIONS),
                        help="발굴 지역 (반복 지정 가능, 기본: 서울)")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    kinds = list(args.kind or [])
    if args.discover and "cafeteria" not in kinds:
        kinds.append("cafeteria")
    if args.discover_buffet and "buffet" not in kinds:
        kinds.append("buffet")

    if not (args.geocode or kinds):
        parser.error("--geocode 또는 --kind 중 하나는 지정해야 합니다.")

    client = KakaoClient(get_key("KAKAO_REST_KEY"))
    conn = connect()
    try:
        if args.geocode:
            print("좌표 보정 중…", file=sys.stderr)
            print(f"  {backfill_coords(client, conn, args.limit):,}건 채움")
        for region in args.region or ["서울"]:
            for kind in kinds:
                spec = KINDS[kind]
                # 구내식당만 위탁급식사 등 보조 키워드를 받는다 — 상호가
                # "아워홈 서울역빌딩"처럼 등록돼 카테고리 검색으로만은 덜 걸린다.
                keywords = (args.keyword or spec.keywords
                            if kind == "cafeteria" else spec.keywords)
                print(f"[{region}] {spec.label} POI 발굴 중…", file=sys.stderr)
                places = discover(client, keywords, kind=kind, region=region)
                linked, added = store(conn, places, kind=kind)
                print(f"  [{region}] {spec.label} {len(places):,}건 "
                      f"(매칭 {linked:,} / 신규 {added:,})")
        print(f"  API 호출 {client.calls:,}회")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

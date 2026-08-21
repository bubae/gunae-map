"""엔티티 해소 — 같은 구내식당의 중복 레코드를 하나로 묶는다.

중복이 생기는 경로:
  1. 같은 건물의 구내식당이 일반음식점과 휴게음식점으로 각각 신고된 경우
  2. 이후 카카오 POI·타 지자체 소스를 합칠 때

전수 비교는 O(n²)라 좌표 격자로 블로킹한 뒤, 같은 격자 이웃 안에서만
거리와 상호명 유사도를 본다. 좌표가 없는 레코드는 주소 기반으로 따로 묶는다.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict

from rapidfuzz import fuzz

from ..db import connect
from .normalize import distinguishers

# 같은 식당으로 볼 최대 거리와 최소 상호명 유사도.
MAX_DISTANCE_M = 100.0
MIN_NAME_SIMILARITY = 80.0

# 격자 한 칸 ≈ 위도 0.001° ≈ 111m. 3×3 이웃까지 보면 100m 반경을 덮는다.
GRID = 0.001


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class UnionFind:
    def __init__(self) -> None:
        self._parent: dict[int, int] = {}

    def find(self, x: int) -> int:
        self._parent.setdefault(x, x)
        root = x
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[x] != root:  # 경로 압축
            self._parent[x], x = root, self._parent[x]
        return root

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # 낮은 id를 대표로 삼아 결과를 결정적으로 만든다.
            lo, hi = (ra, rb) if ra < rb else (rb, ra)
            self._parent[hi] = lo

    def groups(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = defaultdict(list)
        for node in self._parent:
            out[self.find(node)].append(node)
        return out


def same_venue(a: dict, b: dict) -> bool:
    """두 레코드가 같은 식당인지 판정한다."""
    # 위치 구분 표지가 서로 다르면 상호명이 아무리 비슷해도 다른 식당이다.
    # (김포공항 웰리앤카페테리아 동편 vs 서편 — 유사도 95%인데 별개 매장)
    da, db = distinguishers(a.get("name")), distinguishers(b.get("name"))
    if da and db and da != db:
        return False

    similarity = fuzz.token_set_ratio(a["name_norm"], b["name_norm"])
    if similarity < MIN_NAME_SIMILARITY:
        return False

    if a["lat"] is not None and b["lat"] is not None:
        return haversine_m(a["lat"], a["lng"], b["lat"], b["lng"]) <= MAX_DISTANCE_M

    # 좌표가 없으면 주소가 정확히 같을 때만 인정한다. 상호명 유사도만으로
    # 묶으면 서로 다른 건물의 "구내식당"들이 전부 하나로 뭉친다.
    addr_a = a["road_address"] or a["jibun_address"]
    addr_b = b["road_address"] or b["jibun_address"]
    return bool(addr_a) and addr_a == addr_b


def _cell(lat: float, lng: float) -> tuple[int, int]:
    return (int(lat / GRID), int(lng / GRID))


def build_links(rows: list[dict]) -> dict[int, int]:
    """venue_id -> canonical_id 매핑을 만든다 (대표는 자기 자신 제외)."""
    uf = UnionFind()
    for row in rows:
        uf.find(row["id"])

    # 좌표가 있는 레코드는 격자 블로킹.
    grid: dict[tuple[int, int], list[dict]] = defaultdict(list)
    no_coords: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row["lat"] is not None and row["lng"] is not None:
            grid[_cell(row["lat"], row["lng"])].append(row)
        else:
            addr = row["road_address"] or row["jibun_address"]
            if addr:
                no_coords[addr].append(row)

    for (cx, cy), bucket in grid.items():
        # 3×3 이웃을 모아 비교 후보를 만든다. 각 쌍을 한 번만 보도록
        # 이웃 셀은 좌표 순서가 큰 쪽만 가져온다.
        candidates = list(bucket)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if (dx, dy) <= (0, 0):
                    continue
                candidates.extend(grid.get((cx + dx, cy + dy), []))

        for i, a in enumerate(candidates):
            for b in candidates[i + 1:]:
                if a["id"] != b["id"] and same_venue(a, b):
                    uf.union(a["id"], b["id"])

    for bucket in no_coords.values():
        for i, a in enumerate(bucket):
            for b in bucket[i + 1:]:
                if same_venue(a, b):
                    uf.union(a["id"], b["id"])

    links: dict[int, int] = {}
    for canonical, members in uf.groups().items():
        for member in members:
            if member != canonical:
                links[member] = canonical
    return links


def resolve(conn) -> dict[str, int]:
    rows = [
        dict(r)
        for r in conn.execute(
            """SELECT id, name, name_norm, road_address, jibun_address, lat, lng
               FROM venues WHERE suppressed = 0"""
        ).fetchall()
    ]
    links = build_links(rows)

    conn.execute("DELETE FROM venue_links")
    conn.executemany(
        "INSERT INTO venue_links (venue_id, canonical_id) VALUES (?, ?)",
        list(links.items()),
    )
    conn.commit()

    return {
        "총 레코드": len(rows),
        "중복으로 병합": len(links),
        "고유 식당": len(rows) - len(links),
    }


def main() -> int:
    argparse.ArgumentParser(description="구내식당 중복 레코드 병합").parse_args()
    conn = connect()
    stats = resolve(conn)
    conn.close()

    print("=== 엔티티 해소 결과 ===")
    for label, value in stats.items():
        print(f"  {label:12} {value:,}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

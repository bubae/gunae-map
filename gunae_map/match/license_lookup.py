"""카카오 POI를 전체 인허가 데이터와 주소로 대조해 법적 상태를 복원한다.

상호명 정규식으로 뽑은 후보는 82건뿐이지만, 캐시에는 서울 식품접객업 70만 건이
통째로 들어 있다. 카카오가 `음식점 > 구내식당`으로 분류한 POI의 주소를 이
전체 집합에서 찾으면, 상호명이 "구내식당"과 무관해도 영업신고 여부를 알 수 있다.

주소 대조가 핵심이라 정규화가 전부다. 카카오는 "서울 중구 남대문로 109",
인허가는 "서울특별시 중구 남대문로 109, 국제빌딩 지하1층"으로 준다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys

from ..config import DATA_DIR, SEOUL_DATASETS
from ..db import connect
from .normalize import clean, normalize_name

CACHE_DIR = DATA_DIR / "cache" / "seoul"

# 개방이 법적으로 명확한 업종.
CLEAR_TYPES = {"일반음식점", "휴게음식점", "제과점영업"}

# 카카오는 "경기 성남시…", 인허가는 "경기도 성남시…"로 준다. 시도 표기를
# 짧은 쪽으로 통일해야 대조가 된다.
_SIDO_RE = re.compile(
    r"^(서울특별시|서울|부산광역시|부산|대구광역시|대구|인천광역시|인천"
    r"|광주광역시|광주|대전광역시|대전|울산광역시|울산|세종특별자치시|세종"
    r"|경기도|경기|강원특별자치도|강원도|강원|충청북도|충북|충청남도|충남"
    r"|전북특별자치도|전라북도|전북|전라남도|전남|경상북도|경북|경상남도|경남"
    r"|제주특별자치도|제주도|제주)\b"
)
_SIDO_SHORT = {
    "서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구",
    "인천광역시": "인천", "광주광역시": "광주", "대전광역시": "대전",
    "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기",
    "강원특별자치도": "강원", "강원도": "강원", "충청북도": "충북",
    "충청남도": "충남", "전북특별자치도": "전북", "전라북도": "전북",
    "전라남도": "전남", "경상북도": "경북", "경상남도": "경남",
    "제주특별자치도": "제주", "제주도": "제주",
}
_SPACE_RE = re.compile(r"\s+")

# 괄호 안에는 법정동·건물명·층이 들어간다. 지자체마다 표기가 다르다.
#   서울  "…양재대로115길 45, 102호 (길동)"
#   인천  "…주안로104번길 12(2층 주안동)"        ← 쉼표가 없다
# 쉼표부터 자르면 인천은 괄호가 통째로 남고, 서울도 괄호 안에 쉼표가 있으면
# "…사직로8길 34 (내수동" 처럼 깨진다. 괄호를 먼저 걷어내야 한다.
# 닫히지 않은 괄호도 함께 지운다.
_PAREN_RE = re.compile(r"\([^)]*\)?")


def address_key(address: str | None) -> str | None:
    """대조용 주소 키. 괄호·쉼표 뒤 상세를 버리고 시도 표기를 통일한다."""
    if not address:
        return None
    text = _PAREN_RE.sub(" ", address).split(",")[0].strip()
    m = _SIDO_RE.match(text)
    if m:
        sido = m.group(1)
        text = _SIDO_SHORT.get(sido, sido) + text[m.end():]
    text = _SPACE_RE.sub(" ", text).strip()
    return text or None


# 전량 재적재라 매번 새로 만든다. 컬럼을 추가해도 마이그레이션이 필요 없다.
SCHEMA = """
DROP TABLE IF EXISTS license_index;
CREATE TABLE license_index (
    addr_key      TEXT NOT NULL,
    name          TEXT NOT NULL,
    license_type  TEXT NOT NULL,
    trade_state   TEXT,
    full_address  TEXT,          -- 층 정보가 들어 있는 원본 주소
    PRIMARY KEY (addr_key, name, license_type)
);
CREATE INDEX idx_license_addr ON license_index (addr_key);
"""


def _gyeonggi_rows() -> list[tuple[str, str, str, str, str]]:
    """경기 캐시에서 영업 중 업소를 뽑아 색인 행으로 만든다."""
    from ..ingest.gyeonggi_license import CACHE_DIR as GG_DIR, to_license_row

    if not GG_DIR.exists():
        return []
    rows: list[tuple[str, str, str, str, str]] = []
    for page in sorted(GG_DIR.glob("*.json")):
        payload = json.loads(page.read_text(encoding="utf-8"))
        for row in payload.get("rows") or []:
            parsed = to_license_row(row)
            if not parsed:
                continue
            full, name, license_type, state = parsed
            key = address_key(full)
            if key:
                rows.append((key, name, license_type, state, full))
    return rows


def _incheon_rows() -> list[tuple[str, str, str, str, str]]:
    """인천 CSV에서 색인 행을 만든다. 영업상태 컬럼이 없어 전량이 영업 중이다."""
    from ..ingest.incheon_license import iter_rows, to_license_row

    rows: list[tuple[str, str, str, str, str]] = []
    for row in iter_rows():
        parsed = to_license_row(row)
        if not parsed:
            continue
        full, name, license_type, state = parsed
        key = address_key(full)
        if key:
            rows.append((key, name, license_type, state, full))
    return rows


def build_index(conn) -> int:
    """캐시된 인허가 전량에서 '영업 중' 업소의 주소 색인을 만든다.

    서울(열린데이터광장)과 경기(경기데이터드림)는 응답 형태가 달라 따로 읽지만,
    주소 키로 정규화하고 나면 같은 테이블에 섞어도 된다.
    """
    conn.executescript(SCHEMA)

    total = 0
    for license_type, service in SEOUL_DATASETS.items():
        service_dir = CACHE_DIR / service
        if not service_dir.exists():
            print(f"  {license_type}: 캐시 없음, 건너뜀", file=sys.stderr)
            continue

        rows: list[tuple[str, str, str, str, str]] = []
        for page in sorted(service_dir.glob("*.json")):
            body = json.loads(page.read_text(encoding="utf-8"))
            for row in body.get("row") or []:
                state = clean(row.get("TRDSTATENM")) or ""
                if state not in {"영업/정상", "영업"}:
                    continue
                full = clean(row.get("RDNWHLADDR")) or clean(row.get("SITEWHLADDR"))
                key = address_key(full)
                name = clean(row.get("BPLCNM"))
                if key and name:
                    rows.append((key, name, license_type, state, full or ""))

        conn.executemany(
            """INSERT OR IGNORE INTO license_index
               (addr_key, name, license_type, trade_state, full_address)
               VALUES (?,?,?,?,?)""",
            rows,
        )
        total += len(rows)
        print(f"  서울 {license_type}: 영업 중 {len(rows):,}건 색인", file=sys.stderr)

    for label, rows in (("경기", _gyeonggi_rows()), ("인천", _incheon_rows())):
        if not rows:
            continue
        conn.executemany(
            """INSERT OR IGNORE INTO license_index
               (addr_key, name, license_type, trade_state, full_address)
               VALUES (?,?,?,?,?)""",
            rows,
        )
        total += len(rows)
        print(f"  {label} 일반음식점: 영업 중 {len(rows):,}건 색인", file=sys.stderr)

    conn.commit()
    return total


def apply_to_venues(conn) -> dict[str, int]:
    """legal_status가 unknown인 후보를 인허가와 대조해 상태와 층을 채운다.

    주소만 같으면 같은 건물 다른 업소일 수 있으니 약한 근거('clear_addr')로,
    상호명까지 같으면 그 업소 자신의 인허가로 보고 강한 근거('clear')로 둔다.
    """
    from ..ingest.kakao_local import floor_tier

    targets = conn.execute(
        """SELECT id, name, road_address, jibun_address FROM venues
           WHERE legal_status = 'unknown' AND suppressed = 0"""
    ).fetchall()

    exact = addr_only = 0
    for row in targets:
        for address in (row["road_address"], row["jibun_address"]):
            key = address_key(address)
            if not key:
                continue
            hits = conn.execute(
                """SELECT name, license_type, full_address FROM license_index
                   WHERE addr_key = ?
                     AND license_type IN ('일반음식점','휴게음식점','제과점영업')""",
                (key,),
            ).fetchall()
            if not hits:
                continue

            same_name = next(
                (h for h in hits if normalize_name(h["name"]) == normalize_name(row["name"])),
                None,
            )
            hit = same_name or hits[0]
            status = "clear" if same_name else "clear_addr"
            conn.execute(
                """UPDATE venues SET legal_status = ?, license_type = ?, floor_tier = ?
                   WHERE id = ?""",
                (status, hit["license_type"], floor_tier(hit["full_address"]), row["id"]),
            )
            if same_name:
                exact += 1
            else:
                addr_only += 1
            break

    conn.commit()
    total = exact + addr_only
    return {
        "대상": len(targets),
        "상호+주소 일치": exact,
        "주소만 일치": addr_only,
        "미매칭": len(targets) - total,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="주소 대조로 인허가 상태 복원")
    parser.add_argument("--build", action="store_true", help="주소 색인 생성")
    parser.add_argument("--apply", action="store_true", help="후보에 상태 반영")
    args = parser.parse_args()

    if not (args.build or args.apply):
        parser.error("--build 또는 --apply 중 하나는 지정해야 합니다.")

    conn = connect()
    try:
        if args.build:
            print("인허가 주소 색인 생성 중…", file=sys.stderr)
            print(f"  총 {build_index(conn):,}건")
        if args.apply:
            stats = apply_to_venues(conn)
            print("=== 주소 대조 결과 ===")
            for label, value in stats.items():
                print(f"  {label:6} {value:,}건")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

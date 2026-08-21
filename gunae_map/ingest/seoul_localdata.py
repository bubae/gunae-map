"""서울 열린데이터광장 인허가 데이터 수집.

옛 localdata.go.kr은 2026-04-16 폐쇄되어 파일 URL(file.localdata.go.kr)이
모두 죽었다. 서울시는 동일한 LOCALDATA 스키마를 OpenAPI로 승계했고, 좌표와
도로명주소·영업상태까지 포함하므로 후보 생성의 주 소스로 이쪽을 쓴다.

인증키당 1일 1,000회 / 1회 1,000건 제한이 있고 전량이 약 70만 건(=700콜)이라
받은 페이지는 반드시 디스크에 캐시해 재실행 때 쿼터를 태우지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Iterator

import requests

from ..config import (
    ACTIVE_STATES,
    CAFETERIA_EXCLUDE_RE,
    CAFETERIA_NAME_RE,
    DATA_DIR,
    SEOUL_DATASETS,
    get_key,
)
from ..db import init
from ..match.normalize import clean, normalize_name, tm_to_wgs84

BASE_URL = "http://openapi.seoul.go.kr:8088"
PAGE_SIZE = 1000
SAMPLE_PAGE_SIZE = 5  # 'sample' 키는 1~5행만 준다
CACHE_DIR = DATA_DIR / "cache" / "seoul"


class SeoulApiError(RuntimeError):
    pass


def _fetch_page(key: str, service: str, start: int, end: int) -> dict:
    url = f"{BASE_URL}/{key}/json/{service}/{start}/{end}/"
    last_error: Exception | None = None

    for attempt in range(3):
        try:
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, json.JSONDecodeError) as exc:
            last_error = exc
            time.sleep(2 * (attempt + 1))
            continue

        # 인증키/쿼터 오류는 최상위 RESULT로 온다.
        if "RESULT" in payload:
            result = payload["RESULT"]
            raise SeoulApiError(f"{result.get('CODE')}: {result.get('MESSAGE')}")

        body = payload.get(service)
        if body is None:
            raise SeoulApiError(f"예상치 못한 응답 형태: {list(payload)[:3]}")

        code = body.get("RESULT", {}).get("CODE")
        if code == "INFO-200":  # 해당 범위에 데이터 없음
            return {"list_total_count": body.get("list_total_count", 0), "row": []}
        if code and code != "INFO-000":
            raise SeoulApiError(f"{code}: {body['RESULT'].get('MESSAGE')}")
        return body

    raise SeoulApiError(f"3회 재시도 후 실패: {last_error}")


def iter_rows(key: str, service: str, *, limit: int | None = None) -> Iterator[dict]:
    """서비스의 전체 행을 순회한다. 페이지 단위로 디스크에 캐시한다."""
    is_sample = key == "sample"
    page_size = SAMPLE_PAGE_SIZE if is_sample else PAGE_SIZE
    cache_dir = CACHE_DIR / service
    cache_dir.mkdir(parents=True, exist_ok=True)

    total: int | None = None
    start = 1
    yielded = 0

    while True:
        end = start + page_size - 1
        cache_file = cache_dir / f"{start:07d}-{end:07d}.json"

        if cache_file.exists():
            body = json.loads(cache_file.read_text(encoding="utf-8"))
        else:
            body = _fetch_page(key, service, start, end)
            cache_file.write_text(
                json.dumps(body, ensure_ascii=False), encoding="utf-8"
            )
            time.sleep(0.2)  # 서버 배려

        if total is None:
            total = int(body.get("list_total_count") or 0)
            print(f"  {service}: 전체 {total:,}건", file=sys.stderr)

        rows = body.get("row") or []
        if not rows:
            break

        for row in rows:
            yield row
            yielded += 1
            if limit is not None and yielded >= limit:
                return

        start = end + 1
        if is_sample:  # sample 키는 1페이지만 유효
            break
        if total and start > total:
            break


def is_cafeteria_candidate(row: dict) -> bool:
    name = row.get("BPLCNM") or ""
    if not CAFETERIA_NAME_RE.search(name):
        return False
    if CAFETERIA_EXCLUDE_RE.search(name):
        return False
    return (clean(row.get("TRDSTATENM")) or "") in ACTIVE_STATES


def to_venue(row: dict, license_type: str) -> dict:
    coords = tm_to_wgs84(row.get("X"), row.get("Y"))
    name = clean(row.get("BPLCNM")) or ""
    return {
        "source": "seoul_localdata",
        "source_key": clean(row.get("MGTNO")) or "",
        "name": name,
        "name_norm": normalize_name(name),
        "road_address": clean(row.get("RDNWHLADDR")),
        "jibun_address": clean(row.get("SITEWHLADDR")),
        "lng": coords[0] if coords else None,
        "lat": coords[1] if coords else None,
        "license_type": license_type,
        "business_type": clean(row.get("UPTAENM")),
        "tel": clean(row.get("SITETEL")),
        "permit_date": clean(row.get("APVPERMYMD")),
        "trade_state": clean(row.get("TRDSTATENM")),
        # 영업신고된 식품접객업소이므로 일반인 개방이 법적으로 명확하다.
        "legal_status": "clear",
    }


UPSERT = """
INSERT INTO venues (source, source_key, name, name_norm, road_address, jibun_address,
                    lat, lng, license_type, business_type, tel, permit_date,
                    trade_state, legal_status)
VALUES (:source, :source_key, :name, :name_norm, :road_address, :jibun_address,
        :lat, :lng, :license_type, :business_type, :tel, :permit_date,
        :trade_state, :legal_status)
ON CONFLICT (source, source_key) DO UPDATE SET
    name          = excluded.name,
    name_norm     = excluded.name_norm,
    road_address  = excluded.road_address,
    jibun_address = excluded.jibun_address,
    lat           = excluded.lat,
    lng           = excluded.lng,
    business_type = excluded.business_type,
    tel           = excluded.tel,
    trade_state   = excluded.trade_state
"""


def ingest(key: str, datasets: dict[str, str], limit: int | None) -> dict[str, int]:
    conn = init()
    stats: dict[str, int] = {}

    for license_type, service in datasets.items():
        scanned = matched = 0
        print(f"[{license_type}] {service} 수집 중…", file=sys.stderr)
        for row in iter_rows(key, service, limit=limit):
            scanned += 1
            if not is_cafeteria_candidate(row):
                continue
            venue = to_venue(row, license_type)
            if not venue["source_key"]:
                continue
            conn.execute(UPSERT, venue)
            matched += 1
        conn.commit()
        stats[license_type] = matched
        print(f"  스캔 {scanned:,}건 → 후보 {matched:,}건", file=sys.stderr)

    conn.close()
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="서울 인허가 데이터에서 구내식당 후보 추출")
    parser.add_argument(
        "--key",
        default=None,
        help="서울 열린데이터광장 인증키. 미지정 시 SEOUL_OPENAPI_KEY 사용.",
    )
    parser.add_argument(
        "--sample",
        action="store_true",
        help="'sample' 키로 배관 점검만 수행 (서비스당 5건).",
    )
    parser.add_argument("--limit", type=int, default=None, help="서비스당 최대 스캔 행 수")
    parser.add_argument(
        "--dataset",
        action="append",
        choices=list(SEOUL_DATASETS),
        help="특정 업종만 수집 (반복 지정 가능)",
    )
    args = parser.parse_args()

    if args.sample:
        key = "sample"
    else:
        key = args.key or get_key("SEOUL_OPENAPI_KEY")

    datasets = (
        {k: SEOUL_DATASETS[k] for k in args.dataset}
        if args.dataset
        else dict(SEOUL_DATASETS)
    )

    try:
        stats = ingest(key, datasets, args.limit)
    except SeoulApiError as exc:
        print(f"API 오류: {exc}", file=sys.stderr)
        return 1

    print("\n=== 후보 적재 결과 ===")
    for license_type, count in stats.items():
        print(f"  {license_type:8} {count:,}건")
    print(f"  {'합계':8} {sum(stats.values()):,}건")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

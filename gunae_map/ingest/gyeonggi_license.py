"""경기데이터드림 일반음식점 인허가 수집.

서울 열린데이터광장은 서울 전용이라, 경기 POI는 법적 상태를 판정할 근거가
없었다. 경기데이터드림 `GENRESTRT`가 그 자리를 메운다 — 485,332건이고
도로명주소·WGS84 좌표·영업상태를 모두 준다(서울과 달리 좌표 변환이 불필요).

주의: curl 기본 User-Agent는 경기도 보안정책에 차단된다. 브라우저 UA가 필요하다.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Iterator

import requests

from ..config import DATA_DIR, get_key
from ..match.normalize import clean

BASE_URL = "https://openapi.gg.go.kr"
SERVICE = "GENRESTRT"
LICENSE_TYPE = "일반음식점"
PAGE_SIZE = 1000  # 경기데이터드림 1회 최대
CACHE_DIR = DATA_DIR / "cache" / "gyeonggi"

# 경기도 WAF가 기본 curl/requests UA를 차단한다.
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

ACTIVE_STATES = {"영업/정상", "영업", "정상"}


class GyeonggiApiError(RuntimeError):
    pass


def _unwrap(payload: dict) -> tuple[int, list[dict]]:
    """경기 응답은 [{head:[...]}, {row:[...]}] 형태로 감싸여 온다."""
    if "RESULT" in payload:  # 최상위 RESULT = 오류
        r = payload["RESULT"]
        raise GyeonggiApiError(f"{r.get('CODE')}: {r.get('MESSAGE')}")

    body = payload.get(SERVICE)
    if not body:
        raise GyeonggiApiError(f"예상치 못한 응답: {list(payload)[:3]}")

    total, rows = 0, []
    for segment in body:
        if not isinstance(segment, dict):
            continue
        if "head" in segment:
            for item in segment["head"]:
                if "list_total_count" in item:
                    total = int(item["list_total_count"])
                if "RESULT" in item and item["RESULT"].get("CODE") not in (None, "INFO-000"):
                    raise GyeonggiApiError(
                        f"{item['RESULT']['CODE']}: {item['RESULT'].get('MESSAGE')}"
                    )
        if "row" in segment:
            rows = segment["row"]
    return total, rows


def fetch_page(session: requests.Session, key: str, index: int) -> tuple[int, list[dict]]:
    url = f"{BASE_URL}/{SERVICE}"
    params = {"KEY": key, "Type": "json", "pIndex": index, "pSize": PAGE_SIZE}

    last: Exception | None = None
    for attempt in range(3):
        try:
            resp = session.get(url, params=params, timeout=60)
            resp.raise_for_status()
            return _unwrap(resp.json())
        except GyeonggiApiError:
            raise
        except (requests.RequestException, json.JSONDecodeError) as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
    raise GyeonggiApiError(f"3회 재시도 후 실패: {last}")


def iter_rows(key: str, *, limit: int | None = None) -> Iterator[dict]:
    """전량 순회. 받은 페이지는 캐시해 재실행 시 API를 다시 때리지 않는다."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers["User-Agent"] = UA

    total: int | None = None
    index = 1
    yielded = 0

    while True:
        cache_file = CACHE_DIR / f"{SERVICE}-{index:05d}.json"
        if cache_file.exists():
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            page_total, rows = payload["total"], payload["rows"]
        else:
            page_total, rows = fetch_page(session, key, index)
            cache_file.write_text(
                json.dumps({"total": page_total, "rows": rows}, ensure_ascii=False),
                encoding="utf-8",
            )
            time.sleep(0.15)

        if total is None:
            total = page_total
            print(f"  {SERVICE}: 전체 {total:,}건 ({-(-total // PAGE_SIZE):,}페이지)",
                  file=sys.stderr)

        if not rows:
            break
        for row in rows:
            yield row
            yielded += 1
            if limit is not None and yielded >= limit:
                return

        if index % 50 == 0:
            print(f"    {index * PAGE_SIZE:,} / {total:,}", file=sys.stderr)
        index += 1
        if total and (index - 1) * PAGE_SIZE >= total:
            break


def to_license_row(row: dict) -> tuple[str, str, str, str] | None:
    """(full_address, name, license_type, state) — 색인 적재용."""
    state = clean(row.get("UNITY_BSN_STATE_NM")) or clean(row.get("BSN_STATE_NM")) or ""
    if state not in ACTIVE_STATES:
        return None
    name = clean(row.get("BIZPLC_NM"))
    full = clean(row.get("REFINE_ROADNM_ADDR")) or clean(row.get("REFINE_LOTNO_ADDR"))
    if not (name and full):
        return None
    return full, name, LICENSE_TYPE, state


def main() -> int:
    parser = argparse.ArgumentParser(description="경기 일반음식점 인허가 수집")
    parser.add_argument("--key", default=None, help="미지정 시 GG_OPENAPI_KEY 사용")
    parser.add_argument("--limit", type=int, default=None, help="최대 수집 행 수")
    args = parser.parse_args()

    key = args.key or get_key("GG_OPENAPI_KEY")

    active = scanned = 0
    try:
        for row in iter_rows(key, limit=args.limit):
            scanned += 1
            if to_license_row(row):
                active += 1
    except GyeonggiApiError as exc:
        print(f"API 오류: {exc}", file=sys.stderr)
        return 1

    print(f"\n스캔 {scanned:,}건 → 영업 중 {active:,}건 (캐시: {CACHE_DIR})")
    print("이어서: python -m gunae_map.match.license_lookup --build --apply")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

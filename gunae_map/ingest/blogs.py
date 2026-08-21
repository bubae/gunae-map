"""블로그·웹문서에서 목격 근거 텍스트를 수집한다 (F3).

카카오맵·네이버 플레이스 리뷰 직접 크롤링은 약관 위반이다. 리뷰성 텍스트는
네이버 검색 API와 다음 검색 API 등 공식 경로로만 가져온다.

수집만 하고 판정하지 않는다 — 개방 여부는 score/extract.py가 LLM으로 뽑는다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests

from ..config import DATA_DIR, get_key

NAVER_BLOG_URL = "https://openapi.naver.com/v1/search/blog.json"
DAUM_WEB_URL = "https://dapi.kakao.com/v2/search/web"

CACHE_DIR = DATA_DIR / "cache" / "blogs"

NAVER_MAX_DISPLAY = 100
NAVER_DAILY_LIMIT = 25_000
DAUM_MAX_SIZE = 50

_TAG_RE = re.compile(r"</?b>")


def strip_tags(text: str) -> str:
    """네이버는 검색어를 <b> 태그로 감싸서 준다."""
    return _TAG_RE.sub("", text or "")


def parse_naver_date(value: str | None) -> str | None:
    """'20260312' → '2026-03-12'."""
    if not value or len(value) != 8 or not value.isdigit():
        return None
    return f"{value[:4]}-{value[4:6]}-{value[6:]}"


class BlogSearcher:
    def __init__(self, naver_id: str, naver_secret: str, kakao_key: str | None) -> None:
        self.naver = requests.Session()
        self.naver.headers.update(
            {"X-Naver-Client-Id": naver_id, "X-Naver-Client-Secret": naver_secret}
        )
        self.kakao = None
        if kakao_key:
            self.kakao = requests.Session()
            self.kakao.headers["Authorization"] = f"KakaoAK {kakao_key}"
        self.calls = 0

    def naver_blog(self, query: str, *, display: int = NAVER_MAX_DISPLAY) -> list[dict]:
        resp = self.naver.get(
            NAVER_BLOG_URL,
            params={"query": query, "display": display, "sort": "sim"},
            timeout=20,
        )
        self.calls += 1
        if resp.status_code == 429:
            time.sleep(5)
            return []
        resp.raise_for_status()
        return [
            {
                "source": "naver_blog",
                "title": strip_tags(item.get("title")),
                "description": strip_tags(item.get("description")),
                "url": item.get("link"),
                "published_at": parse_naver_date(item.get("postdate")),
            }
            for item in resp.json().get("items", [])
        ]

    def daum_web(self, query: str, *, size: int = DAUM_MAX_SIZE) -> list[dict]:
        if self.kakao is None:
            return []
        resp = self.kakao.get(
            DAUM_WEB_URL, params={"query": query, "size": size}, timeout=20
        )
        self.calls += 1
        if resp.status_code == 429:
            time.sleep(5)
            return []
        resp.raise_for_status()
        return [
            {
                "source": "daum_web",
                "title": strip_tags(item.get("title")),
                "description": strip_tags(item.get("contents")),
                "url": item.get("url"),
                "published_at": (item.get("datetime") or "")[:10] or None,
            }
            for item in resp.json().get("documents", [])
        ]


def build_query(venue_name: str) -> str:
    """상호명만으로는 잡음이 많아 개방 여부 단서를 함께 넣는다."""
    return f"{venue_name} 일반인"


def collect(searcher: BlogSearcher, venues: list[dict], *, max_calls: int) -> int:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    total = 0

    for venue in venues:
        if searcher.calls >= max_calls:
            print(f"  호출 한도 {max_calls} 도달, 중단", file=sys.stderr)
            break

        out_file = CACHE_DIR / f"{venue['id']}.json"
        if out_file.exists():
            continue

        query = build_query(venue["name"])
        results: list[dict] = []
        try:
            results.extend(searcher.naver_blog(query))
            results.extend(searcher.daum_web(query))
        except requests.HTTPError as exc:
            print(f"  검색 실패({venue['id']}): {exc}", file=sys.stderr)
            continue

        for r in results:
            r["venue_id"] = venue["id"]
            r["venue_name"] = venue["name"]

        out_file.write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        total += len(results)
        time.sleep(0.1)

    return total


def load_target_venues(conn, limit: int | None) -> list[dict]:
    """블로그 검색은 호출이 비싸다. 제도적 근거가 있는 후보부터 돈다."""
    sql = """SELECT id, name FROM venues
             WHERE suppressed = 0 AND legal_status IN ('clear', 'gray')
             ORDER BY legal_status = 'clear' DESC, id"""
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [dict(r) for r in conn.execute(sql).fetchall()]


def main() -> int:
    parser = argparse.ArgumentParser(description="블로그·웹문서 근거 수집")
    parser.add_argument("--limit", type=int, default=None, help="검색할 최대 후보 수")
    parser.add_argument("--max-calls", type=int, default=2000,
                        help=f"이번 실행 최대 API 호출 (네이버 일 한도 {NAVER_DAILY_LIMIT:,})")
    args = parser.parse_args()

    from ..db import connect

    searcher = BlogSearcher(
        get_key("NAVER_CLIENT_ID"),
        get_key("NAVER_CLIENT_SECRET"),
        get_key("KAKAO_REST_KEY", required=False) or None,
    )

    conn = connect()
    try:
        venues = load_target_venues(conn, args.limit)
    finally:
        conn.close()

    if not venues:
        print("대상 후보가 없습니다. 먼저 인허가 수집을 실행하세요.", file=sys.stderr)
        return 1

    print(f"후보 {len(venues):,}개 검색", file=sys.stderr)
    total = collect(searcher, venues, max_calls=args.max_calls)
    print(f"문서 {total:,}건 수집 (API 호출 {searcher.calls:,}회)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

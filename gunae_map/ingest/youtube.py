"""유튜브 영상 설명란에서 구내식당 목격 근거를 수집한다 (F3).

쿼터 설계가 이 모듈의 핵심이다. YouTube Data API v3는 하루 10,000 units인데
`search.list`가 호출당 100 units라 검색만으로는 하루 100회가 끝이다. 반면
`playlistItems.list`는 1 unit이다.

  1단계 (비쌈, 1회성): search로 구내식당 콘텐츠를 올리는 채널을 발굴한다.
  2단계 (저렴, 반복): 채널의 uploads 재생목록을 통째로 순회한다.
                      채널 500개 × 200영상 ≈ 2,000 units — 사실상 무제한.

수집만 하고 판정은 하지 않는다. "일반인 가능"인지 여부는 score/extract.py가
LLM으로 구조화 추출한다.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

from ..config import DATA_DIR, get_key

API = "https://www.googleapis.com/youtube/v3"
CACHE_DIR = DATA_DIR / "cache" / "youtube"

COST_SEARCH = 100
COST_LIST = 1
DAILY_QUOTA = 10_000

# 구내식당 계열과 뷔페 계열을 나눠 던진다. 후자는 카카오 카테고리로는 안 잡히는
# 식당을 겨냥한 것 — '전라도맛집'은 실제 한식뷔페인데 카카오 분류가 '음식점 > 한식'
# 이라 카테고리 스윕으로는 영원히 안 나온다. 설명란에는 상호와 도로명주소가
# 통째로 들어 있으므로 유튜브가 발굴 수단이 된다.
SEED_QUERIES = [
    # 구내식당 계열
    "구내식당 일반인",
    "구내식당 일반인 이용",
    "청사 구내식당",
    "공공기관 구내식당",
    "시청 구내식당 가성비",
    "구청 구내식당 점심",
    "구내식당 탐방",
    "직원식당 일반인",
    # 뷔페·백반 계열 (카테고리 사각지대)
    "한식뷔페 가성비",
    "점심뷔페 무한리필",
    "집밥뷔페",
    "백반뷔페 혼밥",
    "기사식당 백반",
    "가성비 점심 뷔페 서울",
]


class QuotaExceeded(RuntimeError):
    pass


class YouTubeClient:
    """쿼터를 추적하며 호출하는 얇은 래퍼."""

    def __init__(self, api_key: str, *, budget: int = DAILY_QUOTA) -> None:
        self.api_key = api_key
        self.budget = budget
        self.spent = 0
        self.session = requests.Session()

    def _get(self, endpoint: str, params: dict, cost: int) -> dict:
        if self.spent + cost > self.budget:
            raise QuotaExceeded(
                f"쿼터 예산 초과: {self.spent}/{self.budget} units 사용, "
                f"{cost} units 추가 필요"
            )
        params = {**params, "key": self.api_key}
        resp = self.session.get(f"{API}/{endpoint}", params=params, timeout=30)
        self.spent += cost

        if resp.status_code == 403:
            raise QuotaExceeded(f"API 거부(403): {resp.text[:200]}")
        resp.raise_for_status()
        return resp.json()

    def search_channels(self, query: str, *, max_results: int = 50) -> list[dict]:
        data = self._get(
            "search",
            {
                "part": "snippet",
                "q": query,
                "type": "video",
                "maxResults": max_results,
                "regionCode": "KR",
                "relevanceLanguage": "ko",
            },
            COST_SEARCH,
        )
        return data.get("items", [])

    def uploads_playlist_ids(self, channel_ids: list[str]) -> dict[str, str]:
        """채널의 업로드 재생목록 ID를 조회한다. 50개씩 묶어 1 unit으로 처리."""
        out: dict[str, str] = {}
        for i in range(0, len(channel_ids), 50):
            batch = channel_ids[i : i + 50]
            data = self._get(
                "channels",
                {"part": "contentDetails", "id": ",".join(batch)},
                COST_LIST,
            )
            for item in data.get("items", []):
                uploads = (
                    item.get("contentDetails", {})
                    .get("relatedPlaylists", {})
                    .get("uploads")
                )
                if uploads:
                    out[item["id"]] = uploads
        return out

    def playlist_videos(self, playlist_id: str, *, max_pages: int = 20) -> list[dict]:
        """업로드 재생목록 전량. 호출당 1 unit, 50개씩."""
        items: list[dict] = []
        token: str | None = None
        for _ in range(max_pages):
            params = {"part": "snippet", "playlistId": playlist_id, "maxResults": 50}
            if token:
                params["pageToken"] = token
            try:
                data = self._get("playlistItems", params, COST_LIST)
            except requests.HTTPError as exc:
                # 비공개·삭제된 재생목록은 건너뛴다.
                if exc.response is not None and exc.response.status_code == 404:
                    break
                raise
            items.extend(data.get("items", []))
            token = data.get("nextPageToken")
            if not token:
                break
            time.sleep(0.1)
        return items


def _cache_path(name: str) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / name


def discover_channels(client: YouTubeClient, queries: list[str]) -> dict[str, str]:
    """1단계: 검색으로 채널 후보를 발굴한다. 결과는 캐시해 재실행을 막는다."""
    cache = _cache_path("channels.json")
    known: dict[str, str] = (
        json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    )

    for query in queries:
        try:
            items = client.search_channels(query)
        except QuotaExceeded as exc:
            print(f"  쿼터 소진, 검색 중단: {exc}", file=sys.stderr)
            break
        for item in items:
            snippet = item.get("snippet", {})
            channel_id = snippet.get("channelId")
            if channel_id:
                known[channel_id] = snippet.get("channelTitle", "")
        print(f"  '{query}' → 누적 채널 {len(known)}개", file=sys.stderr)

    cache.write_text(json.dumps(known, ensure_ascii=False, indent=2), encoding="utf-8")
    return known


def crawl_channels(client: YouTubeClient, channels: dict[str, str]) -> int:
    """2단계: 채널별 업로드를 전량 순회해 제목·설명란을 저장한다."""
    videos_dir = _cache_path("videos")
    videos_dir.mkdir(parents=True, exist_ok=True)

    uploads = client.uploads_playlist_ids(list(channels))
    total = 0

    for channel_id, playlist_id in uploads.items():
        out_file = videos_dir / f"{channel_id}.json"
        if out_file.exists():
            total += len(json.loads(out_file.read_text(encoding="utf-8")))
            continue
        try:
            items = client.playlist_videos(playlist_id)
        except QuotaExceeded as exc:
            print(f"  쿼터 소진, 순회 중단: {exc}", file=sys.stderr)
            break

        records = [
            {
                "video_id": i["snippet"]["resourceId"]["videoId"],
                "channel_id": channel_id,
                "channel_title": channels.get(channel_id, ""),
                "title": i["snippet"].get("title", ""),
                "description": i["snippet"].get("description", ""),
                "published_at": i["snippet"].get("publishedAt", ""),
                "url": f"https://www.youtube.com/watch?v={i['snippet']['resourceId']['videoId']}",
            }
            for i in items
            if i.get("snippet", {}).get("resourceId", {}).get("videoId")
        ]
        out_file.write_text(
            json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        total += len(records)
        print(
            f"  {channels.get(channel_id, channel_id)[:24]:24} {len(records):4}개 "
            f"(누적 {total:,} / {client.spent} units)",
            file=sys.stderr,
        )

    return total


def main() -> int:
    parser = argparse.ArgumentParser(description="유튜브 구내식당 근거 수집")
    parser.add_argument("--seed-search", action="store_true",
                        help="1단계: 검색으로 채널 발굴 (쿼터 비쌈)")
    parser.add_argument("--crawl-channels", action="store_true",
                        help="2단계: 채널 업로드 전량 순회 (쿼터 저렴)")
    parser.add_argument("--budget", type=int, default=DAILY_QUOTA,
                        help="이번 실행에서 쓸 최대 units")
    args = parser.parse_args()

    if not (args.seed_search or args.crawl_channels):
        parser.error("--seed-search 또는 --crawl-channels 중 하나는 지정해야 합니다.")

    client = YouTubeClient(get_key("YOUTUBE_API_KEY"), budget=args.budget)

    channels: dict[str, str] = {}
    if args.seed_search:
        print("1단계: 채널 발굴", file=sys.stderr)
        channels = discover_channels(client, SEED_QUERIES)
    else:
        cache = _cache_path("channels.json")
        if not cache.exists():
            print("먼저 --seed-search를 실행하세요.", file=sys.stderr)
            return 1
        channels = json.loads(cache.read_text(encoding="utf-8"))

    if args.crawl_channels:
        print(f"2단계: 채널 {len(channels)}개 순회", file=sys.stderr)
        total = crawl_channels(client, channels)
        print(f"\n영상 {total:,}개 수집 완료")

    print(f"쿼터 사용: {client.spent:,} / {client.budget:,} units")
    return 0


if __name__ == "__main__":
    sys.exit(main())

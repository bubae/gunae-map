"""YouTube 채널 RSS로 영상 설명란 수집 — API 키 없이.

YouTube는 채널마다 공식 RSS를 공개한다:
    https://www.youtube.com/feeds/videos.xml?channel_id=UC...

키가 필요 없고 설명란 전문을 주지만 **최근 15개 영상**만 나온다. 전량이 필요하면
Data API의 playlistItems를 써야 한다(ingest/youtube.py).

검색 기능은 RSS에 없으므로 채널을 알아내는 건 사람 몫이다. 채널 URL을 주면
페이지에서 channel_id를 뽑아 등록한다.

`yt-dlp`나 검색 결과 스크래핑으로 우회할 수 있지만 YouTube 약관 위반이라
쓰지 않는다 — 카카오·네이버 리뷰를 공식 API로만 가져오는 것과 같은 원칙.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

from ..config import DATA_DIR

RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
CACHE_DIR = DATA_DIR / "cache" / "youtube"
CHANNELS_FILE = CACHE_DIR / "channels.json"
VIDEOS_DIR = CACHE_DIR / "videos"

NS = {
    "a": "http://www.w3.org/2005/Atom",
    "m": "http://search.yahoo.com/mrss/",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

_CHANNEL_ID_RE = re.compile(r"UC[0-9A-Za-z_-]{22}")

# 페이지 아무 데서나 UC... 를 집으면 추천 영상의 채널이 잡힌다.
# 이 채널 자신을 가리키는 위치에서만 뽑는다.
_ID_SOURCES = (
    re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[0-9A-Za-z_-]{22})"'),
    re.compile(r'"externalId"\s*:\s*"(UC[0-9A-Za-z_-]{22})"'),
    re.compile(r'<meta itemprop="identifier" content="(UC[0-9A-Za-z_-]{22})"'),
    re.compile(r'"channelId"\s*:\s*"(UC[0-9A-Za-z_-]{22})"'),
)


def _extract_channel_id(html: str) -> str | None:
    for pattern in _ID_SOURCES:
        m = pattern.search(html)
        if m:
            return m.group(1)
    return None


def resolve_channel_id(url_or_id: str) -> tuple[str, str] | None:
    """채널 URL이나 핸들에서 (channel_id, 제목)을 뽑는다.

    이미 UC로 시작하는 ID면 페이지를 받아 제목만 확인한다.
    """
    candidate = url_or_id.strip()

    if _CHANNEL_ID_RE.fullmatch(candidate):
        channel_id = candidate
        page_url = f"https://www.youtube.com/channel/{channel_id}"
    else:
        page_url = candidate if candidate.startswith("http") else (
            f"https://www.youtube.com/{candidate.lstrip('/')}"
        )
        channel_id = None

    try:
        resp = requests.get(page_url, headers={"User-Agent": UA}, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as exc:
        print(f"  채널 페이지 실패({page_url}): {exc}", file=sys.stderr)
        return None

    html = resp.text
    if channel_id is None:
        channel_id = _extract_channel_id(html)
        if not channel_id:
            print(f"  channel_id를 찾지 못함: {page_url}", file=sys.stderr)
            return None

    title_match = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    title = title_match.group(1) if title_match else channel_id
    return channel_id, title


def fetch_rss(channel_id: str) -> list[dict]:
    """채널 RSS에서 최근 영상(최대 15개)의 제목·설명란·게시일을 뽑는다."""
    resp = requests.get(RSS_URL.format(channel_id),
                        headers={"User-Agent": UA}, timeout=30)
    if resp.status_code == 404:
        return []
    resp.raise_for_status()

    root = ET.fromstring(resp.content)
    channel_title = root.findtext("a:title", default="", namespaces=NS)

    records: list[dict] = []
    for entry in root.findall("a:entry", NS):
        video_id = entry.findtext("yt:videoId", namespaces=NS)
        if not video_id:
            continue
        group = entry.find("m:group", NS)
        description = (
            group.findtext("m:description", default="", namespaces=NS)
            if group is not None else ""
        )
        records.append({
            "video_id": video_id,
            "channel_id": channel_id,
            "channel_title": channel_title,
            "title": entry.findtext("a:title", default="", namespaces=NS),
            "description": description,
            "published_at": entry.findtext("a:published", default="", namespaces=NS),
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "source": "rss",
        })
    return records


def load_channels() -> dict[str, str]:
    if CHANNELS_FILE.exists():
        return json.loads(CHANNELS_FILE.read_text(encoding="utf-8"))
    return {}


def save_channels(channels: dict[str, str]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CHANNELS_FILE.write_text(
        json.dumps(channels, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def add_channels(refs: list[str]) -> dict[str, str]:
    channels = load_channels()
    for ref in refs:
        resolved = resolve_channel_id(ref)
        if not resolved:
            continue
        channel_id, title = resolved
        status = "이미 등록됨" if channel_id in channels else "추가"
        channels[channel_id] = title
        print(f"  [{status}] {title} ({channel_id})")
        time.sleep(0.3)
    save_channels(channels)
    return channels


def crawl(channels: dict[str, str]) -> int:
    """등록된 채널 전부의 RSS를 받아 videos 캐시에 쓴다.

    ingest/youtube.py(API 경로)와 같은 디렉터리·같은 스키마를 쓰므로
    score/extract.py는 어느 쪽으로 모았는지 신경 쓰지 않아도 된다.
    """
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    total = 0

    for channel_id, title in channels.items():
        try:
            records = fetch_rss(channel_id)
        except requests.RequestException as exc:
            print(f"  RSS 실패({title}): {exc}", file=sys.stderr)
            continue

        out = VIDEOS_DIR / f"{channel_id}.json"
        # API 경로로 이미 전량을 받아둔 채널은 15개로 덮어쓰지 않는다.
        if out.exists():
            existing = json.loads(out.read_text(encoding="utf-8"))
            if len(existing) > len(records):
                print(f"  {title[:28]:28} 기존 {len(existing)}개 유지 (RSS는 {len(records)}개)")
                total += len(existing)
                continue

        out.write_text(json.dumps(records, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        total += len(records)
        print(f"  {title[:28]:28} {len(records):3}개")
        time.sleep(0.3)

    return total


def main() -> int:
    parser = argparse.ArgumentParser(
        description="YouTube RSS로 영상 설명란 수집 (API 키 불필요)")
    parser.add_argument("--add", action="append", metavar="URL",
                        help="채널 URL/핸들/ID 등록 (반복 지정 가능)")
    parser.add_argument("--crawl", action="store_true",
                        help="등록된 채널의 RSS 수집")
    parser.add_argument("--list", action="store_true", help="등록된 채널 보기")
    args = parser.parse_args()

    if not (args.add or args.crawl or args.list):
        parser.error("--add / --crawl / --list 중 하나는 지정해야 합니다.")

    if args.add:
        print("채널 등록 중…", file=sys.stderr)
        add_channels(args.add)

    channels = load_channels()

    if args.list:
        print(f"=== 등록된 채널 {len(channels)}개 ===")
        for cid, title in channels.items():
            print(f"  {title[:40]:40} {cid}")

    if args.crawl:
        if not channels:
            print("등록된 채널이 없습니다. --add 로 먼저 추가하세요.", file=sys.stderr)
            return 1
        print(f"RSS 수집 중… (채널 {len(channels)}개, 채널당 최근 15개)", file=sys.stderr)
        total = crawl(channels)
        print(f"\n영상 {total:,}개 확보 → {VIDEOS_DIR}")
        print("이어서: python -m gunae_map.score.extract --batch")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

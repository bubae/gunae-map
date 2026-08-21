"""인천광역시 일반음식점 인허가 수집.

서울(열린데이터광장)·경기(경기데이터드림)와 달리 인천은 OpenAPI가 없다.
data.go.kr에 CSV 파일데이터로만 올라온다(연 1회 갱신).

    인천광역시_일반음식점현황  (dataset 15048906, 32,280건)
    컬럼: 인허가관할기관, 업소명, 업종, 업소주소

두 가지가 다르다.

1. **영업상태 컬럼이 없다.** "현황" 데이터라 게시 시점의 영업 중 업소만
   담긴 것으로 보고 전량을 영업 중으로 취급한다. 서울·경기는 폐업까지 담고
   있어 상태로 걸렀지만 여기서는 걸 게 없다.
2. **좌표가 없다.** 주소 대조만 쓰므로 문제되지 않는다 — 좌표는 카카오 POI
   쪽에서 이미 갖고 있다.

주소는 "인천광역시 미추홀구 주안로104번길 12(2층 주안동)" 형태로 층이 괄호
안에 들어 있어 floor_tier 추출이 그대로 된다.
"""

from __future__ import annotations

import argparse
import csv
import sys

import requests

from ..config import DATA_DIR
from ..match.normalize import clean

# data.go.kr 파일 다운로드는 첨부파일 ID로 걸린다. 갱신 때 ID가 바뀌므로
# 데이터셋 상세 페이지에서 다시 뽑아야 한다(--show-source 참고).
DATASET_PK = "15048906"
DETAIL_URL = f"https://www.data.go.kr/tcs/dss/selectFileDataDetailView.do?publicDataPk={DATASET_PK}"
DOWNLOAD_URL = "https://www.data.go.kr/cmm/cmm/fileDownload.do"
ATCH_FILE_ID = "FILE_000000003584260"

CACHE_DIR = DATA_DIR / "cache" / "incheon"
CACHE_FILE = CACHE_DIR / "general_restaurant.csv"

LICENSE_TYPE = "일반음식점"
STATE = "영업/정상"  # 영업상태 컬럼이 없어 고정값을 쓴다

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


def resolve_file_id() -> str | None:
    """상세 페이지에서 현재 첨부파일 ID를 읽는다. 갱신 감지용."""
    import re

    resp = requests.get(DETAIL_URL, headers={"User-Agent": UA}, timeout=30)
    resp.raise_for_status()
    m = re.search(r"atchFileId=(FILE_\d+)", resp.text)
    return m.group(1) if m else None


def download(*, force: bool = False, file_id: str | None = None) -> int:
    """CSV를 받아 캐시에 저장한다. 이미 있으면 건너뛴다."""
    if CACHE_FILE.exists() and not force:
        return CACHE_FILE.stat().st_size

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    params = {
        "atchFileId": file_id or ATCH_FILE_ID,
        "fileDetailSn": "1",
        "insertDataPrcus": "N",
    }
    resp = requests.get(DOWNLOAD_URL, params=params,
                        headers={"User-Agent": UA}, timeout=180)
    resp.raise_for_status()
    if len(resp.content) < 100_000:
        raise RuntimeError(f"응답이 너무 작습니다({len(resp.content)}B) — 파일 ID가 바뀐 듯합니다.")

    CACHE_FILE.write_bytes(resp.content)
    return len(resp.content)


# 응답 헤더는 charset=UTF-8이라고 하지만 실제 파일은 CP949다. 헤더를 믿지 않는다.
ENCODINGS = ("utf-8-sig", "cp949")


def _decode(raw: bytes) -> str:
    for encoding in ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise RuntimeError(f"인코딩을 판별하지 못했습니다: {ENCODINGS}")


def iter_rows():
    """캐시 CSV를 순회한다."""
    if not CACHE_FILE.exists():
        return
    text = _decode(CACHE_FILE.read_bytes())
    yield from csv.DictReader(text.splitlines())


def to_license_row(row: dict) -> tuple[str, str, str, str] | None:
    """(full_address, name, license_type, state) — 색인 적재용."""
    name = clean(row.get("업소명"))
    full = clean(row.get("업소주소"))
    if not (name and full):
        return None
    license_type = clean(row.get("업종")) or LICENSE_TYPE
    return full, name, license_type, STATE


def main() -> int:
    parser = argparse.ArgumentParser(description="인천 일반음식점 인허가 수집")
    parser.add_argument("--force", action="store_true", help="캐시가 있어도 다시 받음")
    parser.add_argument("--show-source", action="store_true",
                        help="현재 첨부파일 ID를 조회해 코드값과 비교")
    args = parser.parse_args()

    if args.show_source:
        current = resolve_file_id()
        status = "일치" if current == ATCH_FILE_ID else "불일치 — 갱신됨"
        print(f"코드값: {ATCH_FILE_ID}\n현재값: {current}  ({status})")
        if current and current != ATCH_FILE_ID:
            print("ATCH_FILE_ID를 갱신하거나 --force --file-id 로 받으세요.")
        return 0

    size = download(force=args.force)
    print(f"  CSV {size:,}B → {CACHE_FILE}", file=sys.stderr)

    scanned = usable = 0
    for row in iter_rows():
        scanned += 1
        if to_license_row(row):
            usable += 1

    print(f"\n스캔 {scanned:,}건 → 색인 대상 {usable:,}건")
    print("이어서: python -m gunae_map.match.license_lookup --build --apply")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""정적 사이트 빌드 — GitHub Pages로 그대로 올릴 수 있는 docs/를 만든다.

뷰어는 Leaflet + OpenStreetMap 타일만 쓰고 지도 API 키가 필요 없다. 데이터도
`data.geojson`을 상대경로로 읽으므로, HTML과 GeoJSON 두 파일만 같은 폴더에
두면 서버 없이 동작한다. 로컬 뷰어(viewer.py)는 요청마다 DB에서 만들지만
여기서는 빌드 시점에 한 번 구워 넣는다 — 정적 호스팅에는 DB가 없다.

Pages는 저장소의 `/docs`를 그대로 서빙할 수 있어 빌드 액션이 필요 없다.
`.nojekyll`이 없으면 Jekyll이 밑줄로 시작하는 파일을 감추므로 함께 둔다.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import PROJECT_ROOT
from ..db import connect
from .geojson import GRADE_ORDER, build_doc

VIEWER_HTML = Path(__file__).with_name("viewer.html")
KST = timezone(timedelta(hours=9))

# 빌드 시점을 페이지에 남긴다. 인허가는 갱신 주기가 길고(인천은 연 1회) 개방
# 여부는 자주 바뀌므로, 언제 만든 데이터인지가 보이지 않으면 오해를 부른다.
STAMP_MARKER = "<!--BUILD_STAMP-->"


def _stamp(count: int, min_grade: str) -> str:
    now = datetime.now(KST).strftime("%Y-%m-%d")
    return (
        f'<p class="sub">{now} 기준 {count:,}곳 ({min_grade} 등급 이상) · '
        '출처: 서울 열린데이터광장 · 경기데이터드림 · 공공데이터포털 · 카카오 로컬 · '
        'OpenStreetMap</p>'
    )


def build(out_dir: Path, min_grade: str) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)

    conn = connect()
    try:
        doc = build_doc(conn, min_grade)
    finally:
        conn.close()

    (out_dir / "data.geojson").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8"
    )

    html = VIEWER_HTML.read_text(encoding="utf-8")
    count = len(doc["features"])
    if STAMP_MARKER in html:
        html = html.replace(STAMP_MARKER, _stamp(count, min_grade))
    (out_dir / "index.html").write_text(html, encoding="utf-8")

    # Jekyll을 끄지 않으면 Pages가 파일을 걸러낼 수 있다.
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="GitHub Pages용 정적 사이트 빌드")
    parser.add_argument("--out-dir", type=Path, default=PROJECT_ROOT / "docs")
    parser.add_argument("--min-grade", default="C", choices=list(GRADE_ORDER))
    args = parser.parse_args()

    count = build(args.out_dir, args.min_grade)
    size = (args.out_dir / "data.geojson").stat().st_size
    print(f"=== {args.out_dir} ===")
    print(f"  index.html")
    print(f"  data.geojson  {count:,}곳 · {size / 1024:,.0f}KB")
    print(f"\n로컬 확인: python -m http.server -d {args.out_dir} 8080")
    return 0


if __name__ == "__main__":
    sys.exit(main())

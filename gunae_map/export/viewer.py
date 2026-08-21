"""결과 뷰어 — 로컬 웹서버로 지도와 표를 띄운다.

WSL2는 localhost를 Windows와 공유하므로, WSL에서 띄우면 Windows 브라우저에서
같은 주소로 바로 접근된다.

GeoJSON은 요청 때마다 DB에서 새로 만든다. 채점을 다시 돌리면 새로고침만 하면
된다 — 파일을 다시 내보낼 필요가 없다.
"""

from __future__ import annotations

import argparse
import json
import sys
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..db import connect
from .geojson import GRADE_ORDER, build_doc, collect

VIEWER_HTML = Path(__file__).with_name("viewer.html")


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, min_grade: str = "C", **kwargs):
        self.min_grade = min_grade
        super().__init__(*args, **kwargs)

    def _send(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802  (BaseHTTPRequestHandler API)
        path = self.path.split("?")[0]

        if path in ("/", "/index.html"):
            self._send(VIEWER_HTML.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/data.geojson":
            conn = connect()
            try:
                doc = build_doc(conn, self.min_grade)
            finally:
                conn.close()
            body = json.dumps(doc, ensure_ascii=False).encode("utf-8")
            self._send(body, "application/geo+json; charset=utf-8")
            return

        self.send_error(404)

    def log_message(self, fmt: str, *args) -> None:
        # 접근 로그는 조용히 — 데이터 요청만 한 줄로.
        if "data.geojson" in (args[0] if args else ""):
            sys.stderr.write("  데이터 요청 처리\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="결과 뷰어 서버")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1",
                        help="WSL→Windows는 기본값으로 충분. 다른 기기에서 보려면 0.0.0.0")
    parser.add_argument("--min-grade", default="C", choices=list(GRADE_ORDER))
    args = parser.parse_args()

    conn = connect()
    try:
        n = len(collect(conn, args.min_grade))
    finally:
        conn.close()

    handler = partial(Handler, min_grade=args.min_grade)
    server = ThreadingHTTPServer((args.host, args.port), handler)

    print(f"후보 {n:,}곳 ({args.min_grade} 등급 이상)")
    print(f"→ http://localhost:{args.port}")
    print("   (WSL에서 띄웠다면 Windows 브라우저에서 같은 주소로 열립니다)")
    print("중지: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n중지됨")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

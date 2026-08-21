"""사람 검수 큐.

자동 판정과 공개 사이에 사람이 한 번 보는 단계를 둔다. 근거 인용문을 함께
내보내서, 검수자가 원문을 다시 찾아보지 않고도 판정의 타당성을 확인할 수 있게
한다.

CSV로 내보내고 CSV로 되받는다. 스프레드시트에서 status 열만 채우면 되도록.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from ..config import PROJECT_ROOT
from ..db import connect

VALID_STATUS = {"pending", "approved", "rejected"}

COLUMNS = [
    "venue_id", "status", "reviewer_note",
    "grade", "score", "families_hit",
    "name", "road_address", "license_type", "legal_status",
    "evidence_count", "quotes", "source_urls",
]

# 검수 우선순위: 등급이 높을수록, 회색지대일수록 먼저 본다.
QUERY = """
SELECT v.id AS venue_id, v.name, v.road_address, v.license_type, v.legal_status,
       s.grade, s.score, s.families_hit,
       COALESCE(r.status, 'pending') AS status,
       COALESCE(r.reviewer_note, '')  AS reviewer_note
FROM venues v
JOIN scores s ON s.venue_id = v.id
LEFT JOIN review r      ON r.venue_id = v.id
LEFT JOIN venue_links l ON l.venue_id = v.id
WHERE v.suppressed = 0
  AND l.venue_id IS NULL
  AND s.grade != 'hold'
ORDER BY (v.legal_status = 'gray') DESC, s.score DESC
"""


def _evidence_digest(conn, venue_id: int, *, max_items: int = 3) -> tuple[int, str, str]:
    """근거 개수와 대표 인용문·출처를 뽑는다."""
    rows = conn.execute(
        """SELECT quote, source_url FROM evidence
           WHERE venue_id = ? AND quote IS NOT NULL AND TRIM(quote) != ''
           ORDER BY observed_at DESC""",
        (venue_id,),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) FROM evidence WHERE venue_id = ?", (venue_id,)
    ).fetchone()[0]

    quotes = " | ".join(r["quote"] for r in rows[:max_items])
    urls = " | ".join(r["source_url"] or "" for r in rows[:max_items])
    return total, quotes, urls


def export(conn, path: Path, *, limit: int | None = None) -> int:
    rows = conn.execute(QUERY).fetchall()
    if limit:
        rows = rows[:limit]

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            record = dict(row)
            count, quotes, urls = _evidence_digest(conn, row["venue_id"])
            record.update(
                evidence_count=count, quotes=quotes, source_urls=urls
            )
            writer.writerow(record)
    return len(rows)


def apply(conn, path: Path) -> dict[str, int]:
    """검수 결과 CSV를 반영한다. status가 유효한 행만 받는다."""
    counts: dict[str, int] = {}
    skipped = 0

    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            status = (row.get("status") or "").strip().lower()
            if status not in VALID_STATUS:
                skipped += 1
                continue
            try:
                venue_id = int(row["venue_id"])
            except (KeyError, TypeError, ValueError):
                skipped += 1
                continue

            conn.execute(
                """INSERT INTO review (venue_id, status, reviewer_note, reviewed_at)
                   VALUES (?, ?, ?, datetime('now'))
                   ON CONFLICT (venue_id) DO UPDATE SET
                     status = excluded.status,
                     reviewer_note = excluded.reviewer_note,
                     reviewed_at = excluded.reviewed_at""",
                (venue_id, status, (row.get("reviewer_note") or "").strip()),
            )
            counts[status] = counts.get(status, 0) + 1

            # 검수자가 거부한 항목은 내보내기에서도 즉시 빠지게 한다.
            if status == "rejected":
                conn.execute(
                    "UPDATE venues SET suppressed = 1 WHERE id = ?", (venue_id,)
                )

    conn.commit()
    if skipped:
        counts["건너뜀"] = skipped
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="검수 큐 내보내기/반영")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--export", action="store_true", help="검수용 CSV 생성")
    group.add_argument("--apply", metavar="CSV", type=Path, help="검수 결과 반영")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--path", type=Path, default=PROJECT_ROOT / "data" / "review" / "queue.csv"
    )
    args = parser.parse_args()

    conn = connect()
    try:
        if args.export:
            count = export(conn, args.path, limit=args.limit)
            print(f"검수 대상 {count:,}건 → {args.path}")
            print("status 열에 approved / rejected 를 채운 뒤 --apply 로 반영하세요.")
        else:
            if not args.apply.exists():
                print(f"파일이 없습니다: {args.apply}", file=sys.stderr)
                return 1
            counts = apply(conn, args.apply)
            print("=== 검수 반영 ===")
            for status, n in counts.items():
                print(f"  {status:10} {n:,}건")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

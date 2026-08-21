"""검수 큐 테스트 — 사람 판단이 데이터에 정확히 반영되는지."""

from __future__ import annotations

import csv

import pytest

from gunae_map.db import init
from gunae_map.review.queue import apply, export


def seed(conn, *, vid: int, name: str, grade: str, score: float,
         legal_status: str = "clear", quote: str | None = None,
         url: str | None = None) -> None:
    conn.execute(
        """INSERT INTO venues (id, source, source_key, name, name_norm,
                               road_address, lat, lng, license_type, legal_status)
           VALUES (?, 'test', ?, ?, ?, '서울특별시 중구 세종대로 110',
                   37.5665, 126.978, '일반음식점', ?)""",
        (vid, f"k{vid}", name, name, legal_status),
    )
    conn.execute(
        "INSERT INTO scores (venue_id, score, grade, families_hit) VALUES (?,?,?,2)",
        (vid, score, grade),
    )
    if quote is not None:
        conn.execute(
            """INSERT INTO evidence (venue_id, family, verdict, quote, source_url,
                                     observed_at)
               VALUES (?, 'F3', 'open', ?, ?, '2026-03-01')""",
            (vid, quote, url),
        )
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = init(tmp_path / "t.db")
    yield c
    c.close()


def read_csv(path):
    with path.open(encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


# --- 내보내기 ----------------------------------------------------------------

def test_export_includes_quote_for_verification(conn, tmp_path):
    """검수자가 원문을 다시 찾지 않도록 인용문을 함께 낸다."""
    seed(conn, vid=1, name="시청 구내식당", grade="A", score=7.0,
         quote="외부인도 이용 가능합니다.", url="https://example.com/a")
    out = tmp_path / "q.csv"
    export(conn, out)

    row = read_csv(out)[0]
    assert row["quotes"] == "외부인도 이용 가능합니다."
    assert row["source_urls"] == "https://example.com/a"
    assert row["evidence_count"] == "1"


def test_held_venues_not_queued(conn, tmp_path):
    """보류 항목은 검수 대상이 아니다."""
    seed(conn, vid=1, name="보류식당", grade="hold", score=0.5)
    out = tmp_path / "q.csv"
    assert export(conn, out) == 0


def test_gray_venues_prioritised(conn, tmp_path):
    """회색지대는 점수가 낮아도 먼저 검수한다."""
    seed(conn, vid=1, name="일반업소", grade="A", score=9.0, legal_status="clear")
    seed(conn, vid=2, name="관공서식당", grade="C", score=2.0, legal_status="gray")

    out = tmp_path / "q.csv"
    export(conn, out)
    assert [r["name"] for r in read_csv(out)] == ["관공서식당", "일반업소"]


def test_new_venues_default_to_pending(conn, tmp_path):
    seed(conn, vid=1, name="새식당", grade="B", score=4.0)
    out = tmp_path / "q.csv"
    export(conn, out)
    assert read_csv(out)[0]["status"] == "pending"


def test_export_respects_limit(conn, tmp_path):
    for i in range(1, 6):
        seed(conn, vid=i, name=f"식당{i}", grade="B", score=4.0)
    out = tmp_path / "q.csv"
    assert export(conn, out, limit=2) == 2


# --- 반영 --------------------------------------------------------------------

def test_apply_records_approval(conn, tmp_path):
    seed(conn, vid=1, name="식당", grade="B", score=4.0)
    out = tmp_path / "q.csv"
    export(conn, out)

    rows = read_csv(out)
    rows[0]["status"] = "approved"
    rows[0]["reviewer_note"] = "전화 확인 완료"
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)

    assert apply(conn, out) == {"approved": 1}
    stored = conn.execute("SELECT status, reviewer_note FROM review").fetchone()
    assert stored["status"] == "approved"
    assert stored["reviewer_note"] == "전화 확인 완료"


def test_rejection_suppresses_venue(conn, tmp_path):
    """거부한 항목은 내보내기에서 즉시 빠져야 한다."""
    seed(conn, vid=1, name="식당", grade="B", score=4.0)
    out = tmp_path / "q.csv"
    export(conn, out)

    rows = read_csv(out)
    rows[0]["status"] = "rejected"
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)

    apply(conn, out)
    assert conn.execute("SELECT suppressed FROM venues WHERE id=1").fetchone()[0] == 1
    assert export(conn, tmp_path / "again.csv") == 0


def test_invalid_status_is_skipped_not_crashed(conn, tmp_path):
    """오타나 빈칸이 있어도 나머지는 반영되어야 한다."""
    seed(conn, vid=1, name="가", grade="B", score=4.0)
    seed(conn, vid=2, name="나", grade="B", score=4.0)

    path = tmp_path / "in.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["venue_id", "status", "reviewer_note"])
        w.writeheader()
        w.writerow({"venue_id": "1", "status": "approved", "reviewer_note": ""})
        w.writerow({"venue_id": "2", "status": "승인", "reviewer_note": ""})

    counts = apply(conn, path)
    assert counts["approved"] == 1
    assert counts["건너뜀"] == 1


def test_apply_is_idempotent(conn, tmp_path):
    seed(conn, vid=1, name="식당", grade="B", score=4.0)
    path = tmp_path / "in.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["venue_id", "status", "reviewer_note"])
        w.writeheader()
        w.writerow({"venue_id": "1", "status": "approved", "reviewer_note": "1차"})

    apply(conn, path)
    apply(conn, path)
    assert conn.execute("SELECT COUNT(*) FROM review").fetchone()[0] == 1

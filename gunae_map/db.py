"""SQLite 스키마와 접속 헬퍼."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS venues (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT    NOT NULL,   -- 'seoul_localdata' 등
    source_key      TEXT    NOT NULL,   -- 원천의 고유 관리번호 (MGTNO)
    name            TEXT    NOT NULL,
    name_norm       TEXT    NOT NULL,
    road_address    TEXT,
    jibun_address   TEXT,
    lat             REAL,
    lng             REAL,
    license_type    TEXT,               -- 일반음식점 / 휴게음식점 / 집단급식소 ...
    business_type   TEXT,               -- 업태 (한식, 커피숍 ...)
    tel             TEXT,
    permit_date     TEXT,
    trade_state     TEXT,
    legal_status    TEXT NOT NULL DEFAULT 'unknown',  -- clear | gray | unknown
    kakao_place_id  TEXT,
    suppressed      INTEGER NOT NULL DEFAULT 0,       -- 기관 요청 등으로 제외
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, source_key)
);

CREATE INDEX IF NOT EXISTS idx_venues_name_norm ON venues (name_norm);
CREATE INDEX IF NOT EXISTS idx_venues_coords    ON venues (lat, lng);

CREATE TABLE IF NOT EXISTS evidence (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    venue_id     INTEGER REFERENCES venues (id) ON DELETE CASCADE,
    family       TEXT NOT NULL,   -- F1 제도 | F2 위치 | F3 목격 | F4 공식
    source_url   TEXT,
    observed_at  TEXT,            -- ISO date, 근거가 관측된 시점
    verdict      TEXT NOT NULL,   -- open | restricted | closed | unclear
    quote        TEXT,            -- 판단 근거 원문 인용 (환각 검수용)
    price_krw    INTEGER,
    hours        TEXT,
    constraints  TEXT,            -- JSON array
    raw_json     TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_evidence_venue ON evidence (venue_id);

CREATE TABLE IF NOT EXISTS scores (
    venue_id      INTEGER PRIMARY KEY REFERENCES venues (id) ON DELETE CASCADE,
    score         REAL NOT NULL,
    grade         TEXT NOT NULL,   -- A | B | C | hold
    families_hit  INTEGER NOT NULL,
    computed_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 동일 식당으로 판정된 레코드를 하나의 대표 id로 묶는다.
-- 같은 건물에 일반음식점과 휴게음식점으로 각각 신고된 경우, 그리고 이후
-- 카카오 POI·타 지자체 소스를 합칠 때 중복이 생긴다.
CREATE TABLE IF NOT EXISTS venue_links (
    venue_id      INTEGER PRIMARY KEY REFERENCES venues (id) ON DELETE CASCADE,
    canonical_id  INTEGER NOT NULL REFERENCES venues (id) ON DELETE CASCADE,
    linked_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_links_canonical ON venue_links (canonical_id);

CREATE TABLE IF NOT EXISTS review (
    venue_id      INTEGER PRIMARY KEY REFERENCES venues (id) ON DELETE CASCADE,
    status        TEXT NOT NULL,   -- pending | approved | rejected
    reviewer_note TEXT,
    reviewed_at   TEXT
);
"""


# 나중에 추가된 컬럼. CREATE TABLE IF NOT EXISTS로는 기존 DB에 안 붙으므로
# 접속 시 없으면 ALTER TABLE로 채운다.
ADDED_COLUMNS = {
    "venues": {
        # cafeteria = 카카오 구내식당 카테고리 또는 인허가 상호명 매칭
        # buffet    = 한식뷔페 카테고리에서 끌어온 것 (성격이 다르므로 구분)
        "venue_kind": "TEXT NOT NULL DEFAULT 'cafeteria'",
        # 지하 | 2층이상 | 1층 | 미상 — 건물 내부 입지 여부의 대리 지표
        "floor_tier": "TEXT",
    }
}


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, columns in ADDED_COLUMNS.items():
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, spec in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {spec}")


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    """접속하면서 스키마를 항상 보장한다.

    전부 CREATE ... IF NOT EXISTS라 비용이 거의 없고, 테이블을 새로 추가했을 때
    기존 DB에 마이그레이션을 잊어 터지는 사고를 원천 차단한다.
    """
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _add_missing_columns(conn)
    conn.commit()
    return conn


# 의도를 드러내려는 호출부를 위한 별칭.
init = connect


if __name__ == "__main__":
    init()
    print(f"초기화 완료: {DB_PATH}")

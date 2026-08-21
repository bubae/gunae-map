"""골든셋 대비 판정 성능 평가.

계획의 완료 기준은 "등급 A precision ≥ 0.95"다. 등급별 precision/recall을
내서 그 기준 충족 여부를 기계적으로 확인한다.

골든셋(`tests/golden.csv`)은 사람이 직접 확인해 라벨링한다. 파이프라인이
만들어낸 판정을 정답으로 쓰면 아무것도 검증하지 못하므로, 이 파일만은
반드시 손으로 채워야 한다.
"""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from pathlib import Path

from ..config import PROJECT_ROOT
from ..db import connect

GOLDEN_PATH = PROJECT_ROOT / "tests" / "golden.csv"
GRADE_ORDER = ["A", "B", "C", "hold"]

# 계획상 완료 기준.
TARGET_A_PRECISION = 0.95


@dataclass
class Metrics:
    grade: str
    tp: int
    fp: int
    fn: int

    @property
    def precision(self) -> float | None:
        total = self.tp + self.fp
        return self.tp / total if total else None

    @property
    def recall(self) -> float | None:
        total = self.tp + self.fn
        return self.tp / total if total else None


def load_golden(path: Path) -> dict[int, bool]:
    """venue_id -> 실제 개방 여부. `is_open` 열은 1/0 또는 true/false."""
    truth: dict[int, bool] = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            raw = (row.get("is_open") or "").strip().lower()
            if raw in {"1", "true", "y", "yes", "o"}:
                truth[int(row["venue_id"])] = True
            elif raw in {"0", "false", "n", "no", "x"}:
                truth[int(row["venue_id"])] = False
    return truth


def load_predictions(conn, venue_ids: list[int]) -> dict[int, str]:
    if not venue_ids:
        return {}
    marks = ",".join("?" * len(venue_ids))
    rows = conn.execute(
        f"SELECT venue_id, grade FROM scores WHERE venue_id IN ({marks})",
        venue_ids,
    ).fetchall()
    return {r["venue_id"]: r["grade"] for r in rows}


def evaluate(truth: dict[int, bool], predicted: dict[int, str]) -> dict[str, Metrics]:
    """등급별로 '이 등급 이상이면 개방으로 예측'했다고 보고 집계한다."""
    results: dict[str, Metrics] = {}

    for cutoff_idx, grade in enumerate(GRADE_ORDER[:-1]):  # hold는 예측이 아님
        tp = fp = fn = 0
        for venue_id, is_open in truth.items():
            pred_grade = predicted.get(venue_id, "hold")
            predicted_open = GRADE_ORDER.index(pred_grade) <= cutoff_idx

            if predicted_open and is_open:
                tp += 1
            elif predicted_open and not is_open:
                fp += 1
            elif not predicted_open and is_open:
                fn += 1
        results[grade] = Metrics(grade, tp, fp, fn)

    return results


def _fmt(value: float | None) -> str:
    return "  n/a " if value is None else f"{value:6.1%}"


def main() -> int:
    parser = argparse.ArgumentParser(description="골든셋 대비 성능 평가")
    parser.add_argument("--golden", type=Path, default=GOLDEN_PATH)
    args = parser.parse_args()

    if not args.golden.exists():
        print(
            f"골든셋이 없습니다: {args.golden}\n"
            "수도권 30곳(개방 20 / 비개방 10)을 직접 확인해 라벨링하세요.\n"
            "열: venue_id, name, is_open, note",
            file=sys.stderr,
        )
        return 1

    truth = load_golden(args.golden)
    if not truth:
        print("골든셋에 유효한 라벨이 없습니다.", file=sys.stderr)
        return 1

    conn = connect()
    try:
        predicted = load_predictions(conn, list(truth))
    finally:
        conn.close()

    missing = set(truth) - set(predicted)
    if missing:
        print(f"주의: 채점되지 않은 골든셋 항목 {len(missing)}개 (hold로 간주)",
              file=sys.stderr)

    results = evaluate(truth, predicted)

    open_count = sum(1 for v in truth.values() if v)
    print(f"=== 골든셋 {len(truth)}건 (개방 {open_count} / 비개방 {len(truth)-open_count}) ===")
    print(f"{'기준':6} {'precision':>10} {'recall':>8} {'TP':>4} {'FP':>4} {'FN':>4}")
    for grade in GRADE_ORDER[:-1]:
        m = results[grade]
        print(f"{grade+' 이상':6} {_fmt(m.precision):>10} {_fmt(m.recall):>8} "
              f"{m.tp:4} {m.fp:4} {m.fn:4}")

    a_precision = results["A"].precision
    print()
    if a_precision is None:
        print(f"등급 A 예측이 없어 기준({TARGET_A_PRECISION:.0%}) 판정 불가")
        return 1
    if a_precision >= TARGET_A_PRECISION:
        print(f"기준 충족: A precision {a_precision:.1%} ≥ {TARGET_A_PRECISION:.0%}")
        return 0
    print(f"기준 미달: A precision {a_precision:.1%} < {TARGET_A_PRECISION:.0%}")
    return 1


if __name__ == "__main__":
    sys.exit(main())

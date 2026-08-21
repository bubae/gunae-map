"""골든셋 평가 로직 테스트."""

from __future__ import annotations

import pytest

from gunae_map.score.evaluate import evaluate, load_golden


def write_golden(path, rows: list[tuple[int, str, str]]):
    lines = ["venue_id,name,is_open,note"]
    lines += [f"{vid},{name},{flag}," for vid, name, flag in rows]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# --- 골든셋 파싱 -------------------------------------------------------------

def test_accepts_common_truthy_spellings(tmp_path):
    path = write_golden(
        tmp_path / "g.csv",
        [(1, "가", "1"), (2, "나", "true"), (3, "다", "Y"), (4, "라", "yes")],
    )
    assert load_golden(path) == {1: True, 2: True, 3: True, 4: True}


def test_accepts_common_falsy_spellings(tmp_path):
    path = write_golden(
        tmp_path / "g.csv", [(1, "가", "0"), (2, "나", "false"), (3, "다", "N")]
    )
    assert load_golden(path) == {1: False, 2: False, 3: False}


def test_unlabelled_rows_are_skipped(tmp_path):
    """아직 확인하지 못한 행은 평가에서 빠져야 한다."""
    path = write_golden(tmp_path / "g.csv", [(1, "가", "1"), (2, "나", "")])
    assert load_golden(path) == {1: True}


# --- 지표 계산 ---------------------------------------------------------------

def test_perfect_prediction_scores_one():
    truth = {1: True, 2: True, 3: False}
    predicted = {1: "A", 2: "A", 3: "hold"}
    m = evaluate(truth, predicted)["A"]
    assert m.precision == 1.0 and m.recall == 1.0


def test_false_positive_lowers_precision():
    truth = {1: True, 2: False}
    predicted = {1: "A", 2: "A"}
    m = evaluate(truth, predicted)["A"]
    assert m.precision == 0.5 and m.recall == 1.0


def test_missed_venue_lowers_recall():
    truth = {1: True, 2: True}
    predicted = {1: "A", 2: "hold"}
    m = evaluate(truth, predicted)["A"]
    assert m.precision == 1.0 and m.recall == 0.5


def test_cutoff_is_cumulative():
    """'B 이상'은 A와 B를 모두 개방으로 예측한 것으로 본다."""
    truth = {1: True, 2: True}
    predicted = {1: "A", 2: "B"}
    results = evaluate(truth, predicted)
    assert results["A"].recall == 0.5
    assert results["B"].recall == 1.0


def test_unscored_venue_treated_as_hold():
    """채점되지 않은 항목을 개방으로 오예측하면 안 된다."""
    truth = {1: True}
    m = evaluate(truth, {})["A"]
    assert m.tp == 0 and m.fn == 1 and m.fp == 0


def test_precision_is_none_when_nothing_predicted():
    """0으로 나누지 않고 n/a를 반환해야 한다."""
    assert evaluate({1: True}, {1: "hold"})["A"].precision is None


def test_all_grades_reported():
    results = evaluate({1: True}, {1: "A"})
    assert set(results) == {"A", "B", "C"}


def test_lenient_cutoff_trades_precision_for_recall():
    """C까지 내리면 recall은 오르고 precision은 떨어지는 게 정상."""
    truth = {1: True, 2: True, 3: False}
    predicted = {1: "A", 2: "C", 3: "C"}
    results = evaluate(truth, predicted)
    assert results["A"].precision == 1.0
    assert results["A"].recall == pytest.approx(0.5)
    assert results["C"].recall == 1.0
    assert results["C"].precision == pytest.approx(2 / 3)

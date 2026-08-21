"""LLM 추출의 순수 로직 테스트 — 네트워크를 쓰지 않는다.

가장 중요한 것은 인용문 대조다. 모델이 근거 문장을 지어내면 데이터셋 전체가
오염되므로, 인용문이 실제 원문에 있는지 기계적으로 검증할 수 있어야 한다.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from gunae_map.score.extract import (
    MODEL,
    Evidence,
    build_user_prompt,
    verify_quotes,
)


def record(**overrides) -> dict:
    base = {
        "video_id": "abc123",
        "title": "서울시청 구내식당 가봤습니다",
        "channel_title": "밥집탐험",
        "published_at": "2026-03-01T09:00:00Z",
        "description": "외부인도 이용 가능합니다. 가격은 6000원이었어요.",
    }
    base.update(overrides)
    return base


# --- 스키마 ------------------------------------------------------------------

def test_quote_and_verdict_are_required():
    """근거 인용 없이 판정만 내놓을 수 없어야 한다."""
    assert set(Evidence.model_json_schema()["required"]) == {"verdict", "quote"}


def test_valid_evidence_parses():
    ev = Evidence(verdict="open", quote="외부인도 이용 가능합니다.", price_krw=6000)
    assert ev.verdict == "open"
    assert ev.constraints == []


def test_invalid_verdict_rejected():
    with pytest.raises(ValidationError):
        Evidence(verdict="maybe", quote="...")


def test_optional_fields_default_to_none():
    ev = Evidence(verdict="unclear", quote="")
    assert ev.venue_name is None and ev.price_krw is None and ev.hours is None


def test_model_is_current_opus():
    assert MODEL == "claude-opus-5"


# --- 프롬프트 ----------------------------------------------------------------

def test_prompt_includes_title_and_body():
    prompt = build_user_prompt(record())
    assert "서울시청 구내식당 가봤습니다" in prompt
    assert "외부인도 이용 가능합니다" in prompt


def test_prompt_tolerates_missing_optional_fields():
    prompt = build_user_prompt({"title": "제목만", "description": "본문"})
    assert "제목만" in prompt and "본문" in prompt
    assert "채널:" not in prompt


def test_prompt_includes_published_date_for_recency():
    """최신성 가중에 쓰이므로 게시일이 모델에 전달되어야 한다."""
    assert "2026-03-01" in build_user_prompt(record())


# --- 인용문 대조 (환각 탐지) --------------------------------------------------

def test_genuine_quote_is_grounded():
    results = [{"video_id": "abc123", "quote": "외부인도 이용 가능합니다."}]
    assert verify_quotes(results, [record()]) == (1, 1)


def test_fabricated_quote_is_caught():
    results = [{"video_id": "abc123", "quote": "누구나 무료로 드실 수 있습니다."}]
    grounded, checked = verify_quotes(results, [record()])
    assert (grounded, checked) == (0, 1)


def test_paraphrased_quote_is_caught():
    """요약·의역도 원문 불일치로 잡아야 한다."""
    results = [{"video_id": "abc123", "quote": "외부인 이용이 가능하다고 함"}]
    assert verify_quotes(results, [record()]) == (0, 1)


def test_quote_matching_title_counts_as_grounded():
    results = [{"video_id": "abc123", "quote": "서울시청 구내식당 가봤습니다"}]
    assert verify_quotes(results, [record()]) == (1, 1)


def test_empty_quotes_are_not_counted():
    """unclear 판정은 인용이 없는 게 정상 — 대조 대상에서 제외."""
    results = [
        {"video_id": "abc123", "quote": ""},
        {"video_id": "abc123", "quote": "   "},
    ]
    assert verify_quotes(results, [record()]) == (0, 0)


def test_unknown_video_id_skipped():
    results = [{"video_id": "없는영상", "quote": "무언가"}]
    assert verify_quotes(results, [record()]) == (0, 0)


def test_mixed_batch_reports_ratio():
    results = [
        {"video_id": "abc123", "quote": "외부인도 이용 가능합니다."},
        {"video_id": "abc123", "quote": "지어낸 문장"},
        {"video_id": "abc123", "quote": "가격은 6000원이었어요."},
    ]
    assert verify_quotes(results, [record()]) == (2, 3)


# --- 블로그 수집 유틸 (네트워크 없음) ----------------------------------------

from gunae_map.ingest.blogs import build_query, parse_naver_date, strip_tags  # noqa: E402


def test_strip_naver_bold_tags():
    assert strip_tags("서울시청 <b>구내식당</b>") == "서울시청 구내식당"


def test_strip_tags_handles_none():
    assert strip_tags(None) == ""


@pytest.mark.parametrize(
    "raw,expected",
    [("20260312", "2026-03-12"), ("", None), (None, None), ("2026", None), ("abcdefgh", None)],
)
def test_parse_naver_date(raw, expected):
    assert parse_naver_date(raw) == expected


def test_query_adds_openness_hint():
    """상호명만 검색하면 잡음이 많아 '일반인' 단서를 붙인다."""
    assert build_query("서울시청 구내식당") == "서울시청 구내식당 일반인"

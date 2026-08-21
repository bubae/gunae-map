"""유튜브 설명란·블로그 본문에서 개방 여부 근거를 구조화 추출한다.

`quote`를 필수 필드로 둔 것이 핵심이다. 모델이 판단 근거가 된 원문을 반드시
인용하게 하면, 검수 단계에서 인용문이 실제 본문에 있는지 대조하는 것만으로
환각 근거를 걸러낼 수 있다.

대량 처리라 Batches API(50% 할인)를 기본 경로로 쓰고, 공통 지시문은 프롬프트
캐싱으로 재사용한다.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Literal

import anthropic
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request
from pydantic import BaseModel, Field

from ..config import DATA_DIR, get_key

MODEL = "claude-opus-5"
MAX_TOKENS = 2000
BATCH_DIR = DATA_DIR / "cache" / "extract"


class Evidence(BaseModel):
    """한 건의 텍스트에서 뽑아낸 구내식당 개방 근거."""

    venue_name: str | None = Field(
        None, description="언급된 구내식당의 상호나 소속 기관명. 불명확하면 null."
    )
    address_hint: str | None = Field(
        None, description="본문에 나온 위치 단서(주소, 지역, 건물명). 없으면 null."
    )
    verdict: Literal["open", "restricted", "closed", "unclear"] = Field(
        description=(
            "open=일반인이 이용 가능하다는 서술. "
            "restricted=직원 전용·출입증 필요 등 제한이 있다는 서술. "
            "closed=운영을 중단했다는 서술. "
            "unclear=구내식당 이야기가 아니거나 개방 여부를 판단할 수 없음."
        )
    )
    quote: str = Field(
        description=(
            "판단 근거가 된 원문을 그대로 인용. 반드시 입력 텍스트에 있는 문장을 "
            "글자 그대로 복사할 것. 근거가 없으면 빈 문자열."
        )
    )
    price_krw: int | None = Field(None, description="1인 식대(원). 없으면 null.")
    hours: str | None = Field(None, description="운영 시간. 없으면 null.")
    constraints: list[str] = Field(
        default_factory=list,
        description="이용 조건 (예: '출입증 필요', '12시 30분 이후만', '현금만').",
    )


SYSTEM_PROMPT = """당신은 한국의 구내식당 정보를 정리하는 데이터 추출기입니다.

주어진 텍스트(유튜브 영상 설명란 또는 블로그 글)를 읽고, 언급된 구내식당이
**일반인(외부인)도 이용 가능한지**에 대한 근거를 추출합니다.

판정 기준:
- open: "누구나 이용 가능", "외부인도 먹을 수 있다", 일반인 신분으로 방문해
  실제로 식사한 후기 등 개방을 뒷받침하는 서술이 있을 때.
- restricted: "직원만", "출입증 필요", "사전 예약 필수", "방문증 발급 후 가능" 등
  제한이 명시된 경우.
- closed: 운영 중단·폐쇄되었다는 서술.
- unclear: 구내식당 이야기가 아니거나, 개방 여부를 판단할 근거가 없을 때.

중요한 규칙:
1. 추측하지 마세요. 텍스트에 근거가 없으면 unclear입니다.
2. quote에는 반드시 입력 텍스트에 실제로 있는 문장을 그대로 복사하세요.
   요약하거나 바꿔 쓰지 마세요. 근거 문장이 없으면 빈 문자열을 넣으세요.
3. 회사 홍보성 소개나 채용 공고에 나오는 "구내식당 완비" 같은 복리후생 문구는
   외부인 개방 근거가 아닙니다 — unclear로 판정하세요."""


def build_user_prompt(record: dict) -> str:
    parts = [f"제목: {record.get('title', '')}"]
    if record.get("channel_title"):
        parts.append(f"채널: {record['channel_title']}")
    if record.get("published_at"):
        parts.append(f"게시일: {record['published_at']}")
    parts.append(f"\n본문:\n{record.get('description', '')}")
    return "\n".join(parts)


def _params(record: dict, effort: str) -> MessageCreateParamsNonStreaming:
    return MessageCreateParamsNonStreaming(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        # 공통 지시문은 매 요청 동일하므로 캐싱해 입력 비용을 줄인다.
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        output_config={
            "effort": effort,
            "format": {
                "type": "json_schema",
                "schema": Evidence.model_json_schema(),
            },
        },
        messages=[{"role": "user", "content": build_user_prompt(record)}],
    )


def extract_one(client: anthropic.Anthropic, record: dict, effort: str = "low") -> Evidence:
    """단건 추출. 소량 테스트와 골든셋 평가용."""
    response = client.messages.parse(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        output_config={"effort": effort},
        output_format=Evidence,
        messages=[{"role": "user", "content": build_user_prompt(record)}],
    )
    if response.parsed_output is None:
        raise RuntimeError(f"파싱 실패 (stop_reason={response.stop_reason})")
    return response.parsed_output


def submit_batch(
    client: anthropic.Anthropic, records: list[dict], effort: str
) -> str:
    """Batches API로 제출한다. 표준 요금의 50%."""
    requests_ = [
        Request(custom_id=r["video_id"], params=_params(r, effort)) for r in records
    ]
    batch = client.messages.batches.create(requests=requests_)
    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    (BATCH_DIR / "last_batch_id.txt").write_text(batch.id, encoding="utf-8")
    return batch.id


def await_batch(client: anthropic.Anthropic, batch_id: str, *, poll: int = 60) -> None:
    while True:
        batch = client.messages.batches.retrieve(batch_id)
        if batch.processing_status == "ended":
            counts = batch.request_counts
            print(
                f"완료: 성공 {counts.succeeded} / 실패 {counts.errored} / "
                f"만료 {counts.expired}",
                file=sys.stderr,
            )
            return
        print(f"  {batch.processing_status}… ({batch.request_counts.processing} 처리 중)",
              file=sys.stderr)
        time.sleep(poll)


def collect_results(client: anthropic.Anthropic, batch_id: str) -> list[dict]:
    """결과를 custom_id로 키잉해 모은다. 순서는 보장되지 않는다."""
    out: list[dict] = []
    for result in client.messages.batches.results(batch_id):
        if result.result.type != "succeeded":
            continue
        message = result.result.message
        if message.stop_reason == "refusal":
            continue
        text = next((b.text for b in message.content if b.type == "text"), None)
        if not text:
            continue
        try:
            payload = Evidence.model_validate_json(text)
        except Exception:
            continue
        out.append({"video_id": result.custom_id, **payload.model_dump()})
    return out


def load_video_records(limit: int | None = None) -> list[dict]:
    videos_dir = DATA_DIR / "cache" / "youtube" / "videos"
    if not videos_dir.exists():
        return []
    records: list[dict] = []
    for path in sorted(videos_dir.glob("*.json")):
        records.extend(json.loads(path.read_text(encoding="utf-8")))
        if limit and len(records) >= limit:
            return records[:limit]
    return records


def verify_quotes(results: list[dict], records: list[dict]) -> tuple[int, int]:
    """인용문이 실제 본문에 있는지 대조한다 — 환각 근거 탐지."""
    by_id = {r["video_id"]: r for r in records}
    checked = grounded = 0
    for res in results:
        quote = (res.get("quote") or "").strip()
        if not quote:
            continue
        source = by_id.get(res["video_id"])
        if source is None:
            continue
        haystack = f"{source.get('title','')}\n{source.get('description','')}"
        checked += 1
        if quote in haystack:
            grounded += 1
    return grounded, checked


def main() -> int:
    parser = argparse.ArgumentParser(description="LLM 근거 추출")
    parser.add_argument("--batch", action="store_true", help="Batches API로 대량 처리")
    parser.add_argument("--limit", type=int, default=None, help="처리할 최대 건수")
    parser.add_argument("--effort", default="low",
                        choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument("--collect", metavar="BATCH_ID", help="완료된 배치 결과 수거")
    args = parser.parse_args()

    client = anthropic.Anthropic(api_key=get_key("ANTHROPIC_API_KEY"))
    records = load_video_records(args.limit)

    if args.collect:
        results = collect_results(client, args.collect)
        grounded, checked = verify_quotes(results, load_video_records())
        out = BATCH_DIR / f"{args.collect}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"결과 {len(results):,}건 → {out}")
        if checked:
            print(f"인용문 대조: {grounded}/{checked} ({grounded/checked:.1%}) 원문 일치")
        return 0

    if not records:
        print("수집된 영상이 없습니다. 먼저 ingest.youtube를 실행하세요.", file=sys.stderr)
        return 1

    if args.batch:
        batch_id = submit_batch(client, records, args.effort)
        print(f"배치 제출: {batch_id} ({len(records):,}건)")
        await_batch(client, batch_id)
        print(f"수거: python -m gunae_map.score.extract --collect {batch_id}")
        return 0

    for record in records:
        evidence = extract_one(client, record, args.effort)
        print(json.dumps(
            {"video_id": record["video_id"], **evidence.model_dump()},
            ensure_ascii=False,
        ))
    return 0


if __name__ == "__main__":
    sys.exit(main())

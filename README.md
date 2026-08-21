# gunae_map — 일반인 개방 구내식당 지도

일반인도 이용할 수 있는 구내식당 정보를 여러 출처에서 교차검증해 데이터셋으로
만들고, 카카오맵 즐겨찾기 폴더로 공유하기 위한 파이프라인.

> **이용 전 확인 필수.** 구내식당의 외부인 개방 여부는 기관 사정으로 예고 없이
> 바뀝니다. 이 데이터셋은 수집 시점의 근거에 기반한 추정이며, 방문 전 해당
> 기관에 직접 확인하시기 바랍니다.

## 설정

```bash
pip install -r requirements.txt
cp .env.example .env   # 키를 채운다
python -m gunae_map.db # SQLite 초기화
```

### 필요한 API 키

| 키 | 발급처 | 용도 | 비용 |
|---|---|---|---|
| `SEOUL_OPENAPI_KEY` | [data.seoul.go.kr](https://data.seoul.go.kr) | 인허가 후보 생성 | 무료 |
| `KAKAO_REST_KEY` | [developers.kakao.com](https://developers.kakao.com) | 좌표·POI 발굴 | 무료 |
| `GG_OPENAPI_KEY` | [data.gg.go.kr](https://data.gg.go.kr) | 경기 인허가 대조 | 무료 |
| `NAVER_CLIENT_ID/SECRET` | [developers.naver.com](https://developers.naver.com/apps) | 블로그 근거 수집 | 무료 |
| `YOUTUBE_API_KEY` | [console.cloud.google.com](https://console.cloud.google.com) | 영상 설명란 수집 | 무료 |
| `ANTHROPIC_API_KEY` | [console.anthropic.com](https://console.anthropic.com) | 근거 구조화 추출 | 종량 |

## 실행

파이프라인은 5단계다. 각 단계는 결과를 DB나 디스크에 남기므로 중간부터 다시
돌릴 수 있다.

```bash
# 1. 후보 생성 — 인허가에서 구내식당 상호를 뽑는다 (SEOUL_OPENAPI_KEY)
python -m gunae_map.ingest.seoul_localdata
python -m gunae_map.ingest.seoul_localdata --sample            # 키 없이 배관 점검
python -m gunae_map.ingest.seoul_localdata --dataset 일반음식점 --limit 50000

# 2. 위치 확정과 POI 발굴 (KAKAO_REST_KEY)
python -m gunae_map.ingest.kakao_local --geocode                # 좌표 없는 후보 보정
python -m gunae_map.ingest.kakao_local --discover \
    --region 서울 --region 인천 --region 경기                     # 구내식당 카테고리
python -m gunae_map.ingest.kakao_local --discover-buffet \
    --region 서울 --region 인천 --region 경기                     # 한식뷔페 카테고리
python -m gunae_map.ingest.gyeonggi_license                     # 경기 인허가 (GG_OPENAPI_KEY)
python -m gunae_map.match.license_lookup --build --apply        # 전체 인허가와 주소 대조
python -m gunae_map.match.resolve                               # 중복 병합

# 3. 근거 수집 (YOUTUBE_API_KEY, NAVER_*)
python -m gunae_map.ingest.youtube --seed-search                # 1회, 쿼터 비쌈
python -m gunae_map.ingest.youtube --crawl-channels             # 반복, 저렴
python -m gunae_map.ingest.blogs --limit 500

# 4. 판정 (ANTHROPIC_API_KEY)
python -m gunae_map.score.extract --batch                       # Batches API, 50% 할인
python -m gunae_map.score.extract --collect <BATCH_ID>          # 인용문 대조 포함
python -m gunae_map.score.confidence                            # 계열 가중 채점

# 5. 검수와 배포
python -m gunae_map.review.queue --export                       # → data/review/queue.csv
python -m gunae_map.review.queue --apply data/review/queue.csv  # status 열 채운 뒤
python -m gunae_map.export.geojson --min-grade B                # → data/export/

# 결과 뷰어 (지도 + 표)
python -m gunae_map.export.viewer                               # http://localhost:8765
python -m gunae_map.export.viewer --min-grade B --port 9000

pytest tests/
```

### 뷰어

`python -m gunae_map.export.viewer` 로 지도와 표를 함께 띄운다. GeoJSON은 요청마다
DB에서 새로 만들므로 채점을 다시 돌린 뒤 새로고침만 하면 된다.

- **WSL에서 띄워도 Windows 브라우저에서 열린다** — WSL2가 localhost를 공유한다.
  다른 기기에서 보려면 `--host 0.0.0.0`.
- 등급은 근거 강도 순서(ordinal)라 파랑 단일 색조 램프로 칠한다. 색만으로
  구분하지 않도록 범례와 표에 등급 문자를 함께 둔다.
- 자치구·상호·등급 필터, 표↔지도 양방향 선택, 라이트/다크 지원.

### 쿼터 설계

| API | 한도 | 대응 |
|---|---|---|
| 서울 열린데이터광장 | 1일 1,000회 / 1회 1,000건 | 페이지를 `data/cache/`에 저장, 재실행 시 재사용 |
| YouTube Data API | 1일 10,000 units | `search`(100u)로 채널만 발굴 → `playlistItems`(1u)로 전량 순회 |
| 네이버 검색 | 1일 25,000회 | `--max-calls`로 상한, 제도적 근거가 있는 후보부터 |
| 카카오 로컬 | **쿼리당 45건**(`pageable_count` 상한) | 서울을 208칸 격자로 분할, 포화 칸은 반경 절반으로 재귀 분할 |
| Claude API | 종량 | Batches API 50% 할인 + 공통 지시문 프롬프트 캐싱 |

## 데이터 소스

**계획 대비 변경:** 원래 전국일반음식점표준데이터(data.go.kr)를 주 소스로 삼으려
했으나, **localdata.go.kr이 2026-04-16 폐쇄**되면서 표준데이터에 기재된
`file.localdata.go.kr/file/...` URL이 전부 죽었다(403 / 접속 거부). data.go.kr
데이터셋 페이지에는 여전히 죽은 URL이 안내되어 있다.

대체로 **서울 열린데이터광장 OpenAPI**를 쓴다. 옛 LOCALDATA 스키마를 그대로
승계했고, 오히려 원본에 없던 좌표·도로명주소·영업상태까지 포함한다.

| 업종 | 서비스 ID | 건수 |
|---|---|---|
| 일반음식점 | `LOCALDATA_072404` | 536,233 |
| 휴게음식점 | `LOCALDATA_072405` | 146,828 |
| 제과점영업 | `LOCALDATA_072218` | 16,714 |

- 좌표 `X`/`Y`는 중부원점 TM(EPSG:2097). WGS84 변환 후 서울 경계로 검증한다.
- 인증키당 **1일 1,000회 / 1회 1,000건**. 전량 약 70만 건 = 약 700콜이라
  받은 페이지는 `data/cache/seoul/`에 저장해 재실행 시 쿼터를 태우지 않는다.

### 실측 결과 (서울, 2026-08-12)

**1단계 — 인허가 상호명 매칭**

| 업종 | 스캔 | 후보 |
|---|---:|---:|
| 일반음식점 | 536,233 | 61 |
| 휴게음식점 | 146,828 | 21 |
| 제과점영업 | 16,714 | 0 |
| **합계** | **699,775** | **82** |

**2단계 — 카카오 구내식당 POI 발굴 (재현율 보완)**

상호명 정규식은 회사명만 걸어놓은 구내식당을 놓친다. 카카오에는
`음식점 > 구내식당` **전용 카테고리**가 있어 상호명과 무관하게 뽑아낼 수 있다.

| 항목 | 값 |
|---|---:|
| 격자 검색으로 발굴한 구내식당 POI | 299 |
| 전체 인허가(영업 중 161,722건)와 주소 대조 성공 | 209 |
| 대조 실패 (법적 상태 미상) | 86 |
| API 호출 | 214 |

인허가와 카카오는 **거의 겹치지 않았다**(82건 중 100m 내 POI가 있는 건 4건).
인허가는 상호에 "구내식당"이 든 곳을, 카카오는 위탁운영사 이름(아워홈,
삼성웰스토리, CJ프레시웨이)으로 등록된 곳을 잡는다. 상호보완적이다.

카카오만 찾아낸 예: KBS 구내식당, CJ프레시웨이 FKI타워 직원식당,
고려대 애기능생활관 학생식당, 경향신문 구내식당, `SJ구내삭당`(원본 오타 —
이름 매칭으로는 원리적으로 불가능).

**최종 등급 분포 (근거 강도순)**

| 등급 | 건수 | 점수 | 근거 |
|---|---:|---|---|
| B | 82 | 3.0~3.5 | 인허가 상호명 직접 매칭 (`clear`) |
| C | 207 | 2.0 | 카카오 POI + 주소 대조 (`clear_addr`) |
| hold | 86 | 0.5 | 카카오 POI만 (`unknown`) |

**주소 대조는 건물 단위라 약한 근거다.** 같은 건물 다른 업소의 인허가와
매칭됐을 수 있어 F1 배점을 절반(1.5)만 준다. 그래서 주소 정황만으로는
공개 기준(B)에 도달하지 못하고, 목격 근거(F3)가 붙어야 올라간다.

### 경기·인천 확장

카카오 POI 발굴은 지역 경계만 바꾸면 그대로 돌아간다(`--region`). 문제는
**인허가 대조**로, 지자체마다 소스가 다르다.

| 지역 | 인허가 소스 | 상태 |
|---|---|---|
| 서울 | 열린데이터광장 `LOCALDATA_072404/072405/072218` | 확보 |
| 경기 | 경기데이터드림 `GENRESTRT` (485,332건) | 확보 |
| 인천 | — | **미확보** |

**경기데이터드림 API 메모** (문서에서 찾기 어려웠던 것들):

- 서비스명은 `GENRESTRT`. 데이터셋 페이지가 JS 렌더링이라 자동 조회가 안 되고,
  포털·data.go.kr 어디에도 평문으로 노출되지 않는다.
- **curl 기본 User-Agent는 보안정책에 차단된다** — 브라우저 UA가 필요하다.
- 서비스명을 키보다 먼저 검증한다. 잘못된 키를 넣어도 `ERROR-310`(서비스 없음)이
  나오므로, 이 오류로는 키 유효성을 판단할 수 없다.
- 응답이 `[{head:[…]}, {row:[…]}]` 형태로 감싸여 온다.
- 서울과 달리 `REFINE_WGS84_LAT/LOGT`로 WGS84 좌표를 바로 준다 (TM 변환 불필요).

### 미해결

- **집단급식소**: 서울 OpenAPI에서 해당 서비스 ID를 아직 찾지 못했다. 회색지대
  판별용이라 후보 생성에는 필수가 아니다.
- **경기 휴게음식점·제과점**: `GENRESTRT` 외 서비스명을 못 찾았다. 서울 기준
  일반음식점이 활성 인허가의 75%라 우선 이것만으로 시작한다.
- **인천 인허가**: 소스 미확보. 인천 POI는 대조가 안 돼 보류 상태로 남는다.

### 크롤링 금지

카카오맵·네이버 플레이스 리뷰 직접 크롤링은 약관 위반이다. 리뷰성 텍스트는
네이버 블로그 검색 API와 다음 검색 API 등 공식 경로로만 수집한다.

## 신뢰도 모델

근거를 **출처 계열(family)** 로 묶고, 계열 내부는 포화시키되 서로 다른 계열이
일치할 때만 점수를 크게 올린다. 단순 중복 카운트는 블로그가 서로 베끼거나 여러
사이트가 같은 인허가 데이터를 재게시할 때 편향되기 때문이다.

| 계열 | 내용 | 점수 |
|---|---|---|
| F1 제도 | 일반음식점/휴게음식점 영업신고 | +3.0 |
| | 집단급식소로만 신고 | +0.5 |
| F2 위치 | 카카오 로컬 POI 존재·좌표 | +0.5 |
| F3 목격 | 유튜브 / 블로그 방문기 | `1.5 × log2(1+n)`, 상한 4.5 |
| F4 공식 | 기관 홈페이지 개방 명시 | +3.0 |
| 부정 | "외부인 불가 / 직원 전용 / 운영 중단" | −4.0 |

최신성 가중 `w = 0.5 ^ (age_years / 2)`. 등급 A(≥6.0)는 **서로 다른 계열 2개
이상**을 요구한다 — 유튜브 영상 10개만으로는 A가 될 수 없다.

## 법적 배경

식약처는 식품위생법상 집단급식소(1회 50명 이상, 비영리·특정다수인)가 불특정
외부인에게 급식하는 것이 위법 소지가 있다고 유권해석했고, 외부인 범위를
"업무·회의·교육 방문자"로 한정했다. 오송 행정타운·서초 법원청사·판교테크노밸리에서
인근 상인 민원으로 실제 제한 사례가 있다.

따라서 **일반음식점/휴게음식점으로 영업신고된 업소**(`legal_status = clear`)와
**집단급식소로만 신고된 곳**(`gray`)을 구분해 다루고, 후자는 경고 문구를 강제로
함께 배포한다. 기관에서 삭제를 요청하면 `venues.suppressed` 플래그로 즉시
제외한다.

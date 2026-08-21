"""설정과 도메인 상수."""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "gunae.db"
DATA_DIR = PROJECT_ROOT / "data"

load_dotenv(PROJECT_ROOT / ".env")


def get_key(name: str, *, required: bool = True) -> str:
    value = os.getenv(name, "").strip()
    if not value and required:
        raise RuntimeError(
            f"{name}가 설정되지 않았습니다. .env.example을 .env로 복사하고 값을 채워주세요."
        )
    return value


# --- 서울 열린데이터광장 데이터셋 -------------------------------------------
# 옛 LOCALDATA(07_24_xx_P) 스키마를 그대로 승계한 서비스들. 코드는 실측 확인함.
SEOUL_DATASETS = {
    "일반음식점": "LOCALDATA_072404",
    "휴게음식점": "LOCALDATA_072405",
    "제과점영업": "LOCALDATA_072218",
}

# --- 후보 판별 --------------------------------------------------------------
# 상호명에 이 패턴이 있으면 구내식당 후보로 본다.
CAFETERIA_NAME_RE = re.compile(
    r"구내식당|구내 ?식당|직원식당|임직원식당|사원식당|사우식당|사내식당"
    r"|후생관|복지동|복지관식당|급식소|카페테리아|cafeteria",
    re.IGNORECASE,
)

# 상호에 위 패턴이 있어도 구내식당이 아닌 경우 (오탐 제거).
CAFETERIA_EXCLUDE_RE = re.compile(
    r"무료급식|경로식당|노인급식|푸드뱅크",
    re.IGNORECASE,
)

# 영업 중인 상태만 후보로 삼는다.
ACTIVE_STATES = {"영업/정상", "영업"}

# 좌표 CRS: 서울 LOCALDATA X/Y는 중부원점 TM (EPSG:2097).
SEOUL_TM_CRS = "EPSG:2097"
WGS84 = "EPSG:4326"

# 변환 결과 sanity check용 서울 경계 (약간 여유 포함).
SEOUL_BBOX = (126.6, 37.35, 127.35, 37.75)  # min_lon, min_lat, max_lon, max_lat

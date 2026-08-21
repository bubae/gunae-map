"""상호명 정규화와 좌표 변환."""

from __future__ import annotations

import re
from functools import lru_cache

from pyproj import Transformer

from ..config import SEOUL_BBOX, SEOUL_TM_CRS, WGS84

# 괄호 안 내용을 통째로 지우면 안 된다. "웰리앤카페테리아(동편)"과 "(서편)"이
# 같은 이름이 되어 서로 다른 식당이 하나로 병합된다. 층·호수처럼 위치를
# 식별하지 않는 구조 정보만 골라서 지운다.
_STRUCTURAL_PAREN_RE = re.compile(
    r"\(\s*(지하\s*)?\d*\s*(층|호|호실|F|f)\s*\)"      # (1층) (지하1층) (203호)
    r"|\(\s*지상\s*\d*\s*층?\s*\)"                    # (지상1층)
)

# 법인격 표기만 지운다. 지점명·호점은 서로 다른 매장을 가르는 정보라 남긴다.
_NOISE_RE = re.compile(r"\[[^\]]*\]|주식회사|㈜|\(주\)|유한회사")
_SPACE_RE = re.compile(r"\s+")

# 같은 건물 안 서로 다른 매장을 가르는 표지. 상호명이 아무리 비슷해도
# 이 표지가 서로 다르면 다른 식당으로 본다.
_DISTINGUISHER_RE = re.compile(
    r"동편|서편|남편|북편"
    r"|동관|서관|남관|북관|본관|별관|신관|구관"
    r"|[동서남북]측"
    r"|제?\d+관|\d+호점|\d+지점"
    r"|[A-Z]동(?![ا-힣])"
)


def normalize_name(name: str | None) -> str:
    """상호명을 비교 가능한 형태로 정규화한다."""
    if not name:
        return ""
    text = _STRUCTURAL_PAREN_RE.sub(" ", name)
    text = _NOISE_RE.sub(" ", text)
    text = _SPACE_RE.sub("", text)
    return text.strip().lower()


def distinguishers(name: str | None) -> frozenset[str]:
    """상호명에서 위치 구분 표지를 뽑는다.

    "웰리앤카페테리아(동편)"과 "(서편)"은 상호명 유사도가 95%를 넘지만
    김포공항 안의 서로 다른 식당이다. 유사도만으로는 절대 못 가른다.
    """
    if not name:
        return frozenset()
    return frozenset(_DISTINGUISHER_RE.findall(name))


@lru_cache(maxsize=1)
def _tm_to_wgs() -> Transformer:
    return Transformer.from_crs(SEOUL_TM_CRS, WGS84, always_xy=True)


def tm_to_wgs84(x: str | float | None, y: str | float | None) -> tuple[float, float] | None:
    """서울 LOCALDATA의 TM 좌표를 (lng, lat)로 변환한다.

    값이 비었거나 변환 결과가 서울 경계를 벗어나면 None을 반환한다.
    좌표가 없는 레코드가 흔하므로 예외를 던지지 않고 조용히 버린다.
    """
    if x is None or y is None:
        return None
    try:
        fx, fy = float(str(x).strip()), float(str(y).strip())
    except ValueError:
        return None
    if fx == 0 or fy == 0:
        return None

    lng, lat = _tm_to_wgs().transform(fx, fy)
    min_lon, min_lat, max_lon, max_lat = SEOUL_BBOX
    if not (min_lon <= lng <= max_lon and min_lat <= lat <= max_lat):
        return None
    return lng, lat


def clean(value: str | None) -> str | None:
    """LOCALDATA는 값을 공백으로 우측 패딩해서 준다."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None

"""오프라인 그림 단서 추출기(색·위치 기반).

API 키가 없는 개발·시연 환경에서 그림 놀이 흐름을 끝까지 검증하기 위한 경량 휴리스틱입니다.
실서비스 추측은 gpt-6-luna 비전 입력이 담당하며, 이 모듈은 '보이는 단서'만 계산합니다.
(심리·발달 해석에 쓰일 수 있는 면적 비율 같은 지표는 사용자에게 노출하지 않습니다.)
"""

from __future__ import annotations

import colorsys
import logging
from collections import Counter
from dataclasses import dataclass, field

from PIL import Image

logger = logging.getLogger(__name__)

BUCKETS = ("white", "dark", "red", "orange", "yellow", "green", "blue", "sky", "brown", "pink", "purple", "gray")


def _bucket(r: int, g: int, b: int) -> str:
    """RGB 픽셀을 색 이름 버킷으로 분류합니다."""
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    hue = h * 360
    if v > 0.9 and s < 0.12:
        return "white"
    if v < 0.22:
        return "dark"
    if s < 0.18:
        return "gray"
    if (hue < 15 or hue >= 345) and v > 0.35:
        return "pink" if s < 0.45 and v > 0.8 else "red"
    if 15 <= hue < 40:
        return "brown" if v < 0.62 else "orange"
    if 40 <= hue < 68:
        return "yellow" if v > 0.55 else "brown"
    if 68 <= hue < 165:
        return "green"
    if 165 <= hue < 215:
        return "sky"
    if 215 <= hue < 255:
        return "blue" if v > 0.3 else "dark"
    if 255 <= hue < 300:
        return "purple"
    return "pink"


@dataclass
class DrawingFeatures:
    """영역별 색 분포와 단서."""

    regions: dict[str, dict[str, float]] = field(default_factory=dict)
    total: dict[str, float] = field(default_factory=dict)
    clues: list[str] = field(default_factory=list)
    scenes: list[str] = field(default_factory=list)
    generic: bool = False  # 색 규칙이 하나도 안 맞아 '대략적인' 단서만 있음(추측 문장 앞에 단서를 붙이지 않음)

    def frac(self, region: str, color: str) -> float:
        """영역(top/middle/bottom/all)의 색 비율."""
        source = self.total if region == "all" else self.regions.get(region, {})
        return source.get(color, 0.0)


def extract_features(image: Image.Image) -> DrawingFeatures:
    """그림에서 영역별 색 비율, 단서, 장면 후보를 계산합니다.

    Args:
        image: RGB 이미지.

    Returns:
        DrawingFeatures.
    """
    feats = DrawingFeatures()
    try:
        small = image.convert("RGB").resize((60, 60))
        pixels = list(small.getdata())
        rows = {"top": range(0, 20), "middle": range(20, 40), "bottom": range(40, 60)}
        total_counter: Counter[str] = Counter()
        for name, rng in rows.items():
            counter: Counter[str] = Counter()
            for y in rng:
                for x in range(60):
                    counter[_bucket(*pixels[y * 60 + x])] += 1
            feats.regions[name] = {k: v / 1200 for k, v in counter.items()}
            total_counter.update(counter)
        feats.total = {k: v / 3600 for k, v in total_counter.items()}
        _derive(feats)
    except Exception:
        logger.exception("그림 단서 추출 실패")
    return feats


SCENE_PRIORITY = ("무지개", "자동차", "물고기", "고양이", "생일 파티", "눈사람", "집", "나무", "바닷속", "밤하늘",
                  "바닷가", "꽃밭", "공원", "재미있는 장면")


COLOR_NAMES = {"dark": "까만", "gray": "회색", "red": "빨간", "orange": "주황", "yellow": "노란", "green": "초록",
               "blue": "파란", "sky": "하늘색", "brown": "갈색", "pink": "분홍", "purple": "보라"}


def _plain_color_clue(f: DrawingFeatures) -> str:
    """규칙에 안 맞는 그림: 실제로 쓰인 색 수에 맞춘 단서(3색 이상 '여러 가지 색', 아니면 '까만 선으로 그린 모양')."""
    used = sorted(((v, c) for c, v in f.total.items() if c != "white" and v >= 0.02), reverse=True)
    if len(used) >= 3:
        return "여러 가지 색"
    if not used:
        return "하얀 종이에 그린 모양"
    return f"{COLOR_NAMES.get(used[0][1], '여러')} 선으로 그린 모양"


def _derive(f: DrawingFeatures) -> None:
    """색 분포로 단서·장면 후보를 추론합니다(규칙 기반). 구체적인 장면일수록 먼저 추측합니다."""
    clues: list[tuple[str, str | None]] = []
    dark_sky = f.frac("top", "dark") + f.frac("top", "blue") > 0.55 and f.frac("top", "dark") > 0.2
    underwater = f.frac("all", "blue") > 0.5 and f.frac("top", "blue") > 0.4 and not dark_sky
    water = f.frac("bottom", "blue") > 0.2 and not underwater
    sky = (f.frac("top", "sky") + f.frac("top", "blue")) > 0.25 and not dark_sky and not underwater
    sun = f.frac("top", "yellow") > 0.012 and not dark_sky
    stars = dark_sky and f.frac("top", "yellow") > 0.004
    grass = f.frac("bottom", "green") > 0.18
    tree = f.frac("middle", "green") + f.frac("top", "green") > 0.10 and f.frac("all", "brown") > 0.01
    snow = f.frac("bottom", "white") > 0.3 and (f.frac("top", "sky") + f.frac("top", "blue")) > 0.3
    red_roof = f.frac("top", "red") + f.frac("middle", "red") > 0.05 and f.frac("middle", "orange") + f.frac("middle", "brown") > 0.03
    pink_lots = f.frac("all", "pink") > 0.05
    orange_round = f.frac("middle", "orange") > 0.12 and not underwater
    orange_fish = underwater and f.frac("middle", "orange") > 0.04
    rainbow = all(f.frac("top", c) + f.frac("middle", c) > 0.015 for c in ("red", "yellow", "green", "blue", "purple"))
    car = f.frac("bottom", "gray") > 0.15 and f.frac("all", "red") > 0.08
    flowers = f.frac("bottom", "pink") + f.frac("bottom", "purple") + f.frac("bottom", "red") > 0.04 and grass

    if underwater:
        clues.append(("파란 바닷물", "바닷속"))
    if orange_fish:
        clues.append(("주황색 물고기 같은 모양", "물고기"))
    if water:
        clues.append(("파란 물", "바닷가"))
    if stars:
        clues.append(("깜깜한 하늘의 별", "밤하늘"))
    if rainbow:
        clues.append(("알록달록한 무지개 색", "무지개"))
    if car:
        clues.append(("빨간 자동차 같은 모양", "자동차"))
    if orange_round and not red_roof and not rainbow:
        clues.append(("주황색 동그라미", "고양이"))
    if pink_lots:
        clues.append(("분홍색 케이크 같은 모양", "생일 파티"))
    if snow:
        clues.append(("하얀 눈", "눈사람"))
    if red_roof:
        clues.append(("빨간 지붕", "집"))
    if tree:
        clues.append(("초록 나무", "나무"))
    if flowers:
        clues.append(("알록달록한 꽃", "꽃밭"))
    if sun:
        clues.append(("노란 해", None))
    if sky:
        clues.append(("파란 하늘", None))
    if grass:
        clues.append(("초록 풀밭", "공원"))
    if not clues:
        # E2E 2차 F-04(2026-12-22): 한 가지 색으로 그린 고래에 "여러 가지 색이 보이네" — 보이는 대로만 말하기
        clues.append((_plain_color_clue(f), None))
        f.generic = True
    scenes = [sc for _, sc in clues if sc]
    scenes = sorted(dict.fromkeys(scenes), key=lambda sc: SCENE_PRIORITY.index(sc) if sc in SCENE_PRIORITY else 99)
    order = {sc: i for i, sc in enumerate(scenes)}
    clues.sort(key=lambda c: order.get(c[1], 50))
    f.clues = [c for c, _ in clues]
    f.scenes = scenes or ["재미있는 장면"]

"""업로드 이미지 검증·정제 가드.

KISA Python 시큐어코딩 가이드 "위험한 형식 파일 업로드" 대응:
    - 화이트리스트(JPEG·PNG)만 허용하고, 확장자·Content-Type 이 아니라 **파일 시그니처(매직 바이트)** 로 판별
    - 크기·해상도 제한, 압축 폭탄(decompression bomb) 방지
    - 파일 시스템에 저장하지 않음(메모리에서만 처리) → 웹쉘 업로드 경로 자체가 없음
    - EXIF(촬영 위치 등) 메타데이터 제거를 위해 픽셀만 남겨 PNG 로 재인코딩

그림 내용은 바꾸지 않습니다(자르기·밝기·자동 회전 보정 없음 — 전처리는 앱에서 공통으로 할 예정).
다만 ① 휴대폰 사진의 EXIF 회전 정보는 '휴대폰 화면에 보이는 방향 그대로' 보이도록 적용합니다
   (테스트 그림 10장 중 5장이 EXIF 로만 세워지는 사진 — 적용하지 않으면 AI 가 눕거나 뒤집힌 그림을 봅니다),
② 요즘 휴대폰 원본(예: 4284×5712, 6~10MB)도 받도록 한도를 넉넉히 두되, JPEG 는 ``draft`` 로 작게 풀어
   메모리·CPU 를 아낍니다(압축 폭탄 방지는 그대로). PNG 는 축소 해제가 안 돼 화소 수를 따로 제한합니다.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from functools import cached_property

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

Image.MAX_IMAGE_PIXELS = 52_000_000  # 약 50MP(8160x6120 휴대폰 원본) 초과 시 DecompressionBombError
PNG_MAX_PIXELS = 25_000_000  # PNG 는 축소 해제(draft)가 없어 더 낮게

JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class ImageValidationError(ValueError):
    """이미지 검증 실패(사용자에게 보여 줄 안전한 메시지 포함)."""


@dataclass
class CleanImage:
    """정제된 이미지(메타데이터 없는 픽셀만).

    - ``jpeg_bytes``: 세션 보관·LLM 전송용(품질 90, 1024px 기준 보통 150~300KB — PNG 의 1/4~1/6,
      Redis 메모리·전송 시간을 줄여 동시 사용자에 유리). 필요할 때 한 번만 만듭니다.
    - ``png_bytes``: 무손실 PNG(호환·테스트용, 필요할 때만 만듦).
    """

    width: int
    height: int
    source_format: str
    image: Image.Image
    exif_rotated: bool = False
    original_size: tuple[int, int] = (0, 0)

    @cached_property
    def jpeg_bytes(self) -> bytes:
        """JPEG(품질 90) — EXIF 없이 픽셀만."""
        buffer = io.BytesIO()
        self.image.save(buffer, format="JPEG", quality=90)
        return buffer.getvalue()

    @cached_property
    def png_bytes(self) -> bytes:
        """PNG(무손실)."""
        buffer = io.BytesIO()
        self.image.save(buffer, format="PNG", compress_level=6)
        return buffer.getvalue()


def detect_format(data: bytes) -> str | None:
    """매직 바이트로 형식을 판별합니다."""
    if data.startswith(JPEG_MAGIC):
        return "JPEG"
    if data.startswith(PNG_MAGIC):
        return "PNG"
    return None


def validate_and_clean(data: bytes, max_bytes: int, max_side: int, llm_side: int) -> CleanImage:
    """이미지를 검증하고 메타데이터를 제거한 PNG 로 재인코딩합니다.

    Args:
        data: 업로드 원본 바이트.
        max_bytes: 최대 바이트.
        max_side: 원본 허용 최대 변 길이.
        llm_side: LLM 전송용 축소 크기.

    Returns:
        CleanImage.

    Raises:
        ImageValidationError: 형식·크기·손상 문제.
    """
    if not data:
        raise ImageValidationError("빈 파일이에요.")
    if len(data) > max_bytes:
        raise ImageValidationError(f"파일이 너무 커요. {max_bytes // (1024 * 1024)}MB 이하로 올려 주세요.")
    fmt = detect_format(data)
    if fmt is None:
        raise ImageValidationError("JPG 또는 PNG 그림만 올릴 수 있어요.")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()  # 손상·위조 파일 검출
        image = Image.open(io.BytesIO(data))
        if image.format not in ("JPEG", "PNG") or image.format != fmt:
            raise ImageValidationError("파일 형식이 확장자와 달라요.")
        original_size = image.size
        if max(image.size) > max_side or min(image.size) < 32:
            raise ImageValidationError("그림 크기가 너무 크거나 작아요.")
        if fmt == "PNG" and image.size[0] * image.size[1] > PNG_MAX_PIXELS:
            raise ImageValidationError("PNG 그림 해상도가 너무 커요. JPG 로 올리거나 크기를 줄여 주세요.")
        orientation = image.getexif().get(0x0112, 1)
        if fmt == "JPEG":
            image.draft("RGB", (llm_side * 2, llm_side * 2))  # 1/2·1/4·1/8 크기로 바로 풀기(메모리 절약)
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA", "P"):
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[-1])
            image = background
        else:
            image = image.convert("RGB")
        image.thumbnail((llm_side, llm_side))
        # 픽셀 바이트만 새 이미지로 복사 → 메타데이터 완전 제거(예전 list(getdata()) 보다 수십 배 빠름 — 동시 사용자 대비)
        clean = Image.frombytes("RGB", image.size, image.tobytes())
        return CleanImage(clean.width, clean.height, fmt, clean, exif_rotated=orientation not in (None, 1),
                          original_size=original_size)
    except ImageValidationError:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageValidationError("그림 해상도가 너무 커요.") from exc
    except Exception as exc:
        logger.warning("이미지 디코딩 실패: %s", type(exc).__name__)
        raise ImageValidationError("그림 파일을 읽을 수 없어요. 다른 파일로 시도해 주세요.") from exc

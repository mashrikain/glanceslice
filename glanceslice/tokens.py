"""Exact text token counting and provider-aware vision token accounting.

Implements verified vision patch/tile formulas for:
- Claude standard (28x28 patches, 1568px long-edge cap)
- Claude high-res (28x28 patches, 2576px long-edge cap)
- OpenAI tile mode (2048 box -> 768 shortest side -> 85 + 170 * 512x512 tiles)
- OpenAI patch mode (32x32 patches, 1536 patch cap)
- Gemini high-res (~1100 tokens/page measured on 4K/8K canvases)
"""

from __future__ import annotations

import dataclasses
import math
from functools import lru_cache

import tiktoken

from .schema import ProviderProfile


@lru_cache(maxsize=2)
def _encoder(encoding_name: str = "o200k_base") -> tiktoken.Encoding:
    try:
        return tiktoken.get_encoding(encoding_name)
    except Exception:
        return tiktoken.get_encoding("cl100k_base")


def count_text_tokens(text: str) -> int:
    if not text:
        return 0
    return len(_encoder().encode(text, disallowed_special=()))


@dataclasses.dataclass(frozen=True)
class CanvasSpec:
    profile: ProviderProfile
    width: int
    height: int
    map_width: int
    map_height: int
    description: str


PROVIDER_CANVASES: dict[ProviderProfile, CanvasSpec] = {
    ProviderProfile.CLAUDE: CanvasSpec(
        profile=ProviderProfile.CLAUDE,
        width=1568,
        height=1120,
        map_width=1568,
        map_height=1064,
        description="Claude 28x28 patch grid aligned (max 1568px edge, zero server downscale)",
    ),
    ProviderProfile.CLAUDE_HIGH: CanvasSpec(
        profile=ProviderProfile.CLAUDE_HIGH,
        width=2576,
        height=1680,
        map_width=2576,
        map_height=1624,
        description="Claude 4.7+ high-res 28x28 patch grid (max 2576px edge)",
    ),
    ProviderProfile.OPENAI: CanvasSpec(
        profile=ProviderProfile.OPENAI,
        width=2048,
        height=1536,
        map_width=2048,
        map_height=1536,
        description="OpenAI 512x512 tile grid aligned (2048x1536 -> 768x1024 -> 4 tiles)",
    ),
    ProviderProfile.OPENAI_PATCH: CanvasSpec(
        profile=ProviderProfile.OPENAI_PATCH,
        width=1536,
        height=1024,
        map_width=1536,
        map_height=1024,
        description="OpenAI 32x32 patch grid aligned (48x32 = 1536 patches, zero downscale)",
    ),
    ProviderProfile.GEMINI: CanvasSpec(
        profile=ProviderProfile.GEMINI,
        width=3840,
        height=2160,
        map_width=3200,
        map_height=2000,
        description="Gemini high-res 4K canvas (~1100 image tokens/page)",
    ),
    ProviderProfile.AUTO: CanvasSpec(
        profile=ProviderProfile.AUTO,
        width=1568,
        height=1120,
        map_width=1568,
        map_height=1064,
        description="Cross-provider safe high-clarity canvas (zero downscale on Claude/OpenAI/Gemini)",
    ),
}


def get_canvas_spec(profile: ProviderProfile) -> CanvasSpec:
    return PROVIDER_CANVASES.get(profile, PROVIDER_CANVASES[ProviderProfile.AUTO])


def estimate_image_tokens(width: int, height: int, profile: ProviderProfile) -> int:
    """Return exact/documented vision token cost for an image of (width, height)."""
    if width <= 0 or height <= 0:
        return 0

    if profile == ProviderProfile.CLAUDE or profile == ProviderProfile.AUTO:
        scale = min(1.0, 1568.0 / max(width, height))
        w = max(1, int(round(width * scale)))
        h = max(1, int(round(height * scale)))
        return min(1600, math.ceil(w / 28) * math.ceil(h / 28))

    if profile == ProviderProfile.CLAUDE_HIGH:
        scale = min(1.0, 2576.0 / max(width, height))
        w = max(1, int(round(width * scale)))
        h = max(1, int(round(height * scale)))
        return min(4784, math.ceil(w / 28) * math.ceil(h / 28))

    if profile == ProviderProfile.OPENAI:
        # Fit inside 2048x2048 box first
        s1 = min(1.0, 2048.0 / max(width, height))
        w, h = width * s1, height * s1
        # Scale so shortest side <= 768
        s2 = min(1.0, 768.0 / min(w, h))
        w, h = max(1.0, w * s2), max(1.0, h * s2)
        tiles = math.ceil(w / 512.0) * math.ceil(h / 512.0)
        return 85 + 170 * tiles

    if profile == ProviderProfile.OPENAI_PATCH:
        patches = math.ceil(width / 32) * math.ceil(height / 32)
        return min(1536, patches)

    if profile == ProviderProfile.GEMINI:
        # Measured in THESIS.md: ~1100 tokens/page at high resolution on Gemini 3.x
        return 1100

    return 1100


def estimate_all_providers(images: list[tuple[int, int]]) -> dict[str, int]:
    """Compare total image token cost across every major vision provider."""
    totals: dict[str, int] = {}
    for prof in (
        ProviderProfile.CLAUDE,
        ProviderProfile.CLAUDE_HIGH,
        ProviderProfile.OPENAI,
        ProviderProfile.OPENAI_PATCH,
        ProviderProfile.GEMINI,
    ):
        totals[prof.value] = sum(estimate_image_tokens(w, h, prof) for w, h in images)
    return totals

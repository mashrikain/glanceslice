"""Exact text token counting and zero-downscale provider-aware vision token accounting.

FIXED in v2 density upgrade:
- Claude standard tier enforces BOTH max long edge <= 1568px AND max <= 1568
  patches (28x28px)! Previous 1568x1120 = 2240 patches was silently resampled
  ~16% smaller by Anthropic, blurring glyphs!
  Exact zero-resample canvas: 1288 x 952 (46 x 34 = 1564 patches) or 1092 x 1092.
- OpenAI tile mode (`detail: high`) scales shortest side down to 768px!
  Previous 2048x1536 was wasted 2x downscale; exact native canvas is 1024 x 768
  (2 x 2 = 4 tiles = 765 tokens, razor-sharp 1:1 pixels!).
- OpenAI 32x32 patch mode cap: 1536 patches -> 1536 x 1024 (48 x 32 = 1536 exact).
- Claude High (4.7+): 2576px edge, 4784 patches -> 2576 x 1456 (92 x 52 = 4784 exact).
- Gemini 3.x: ~1100 tokens/page on 4K/3K high-res canvases.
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
        width=1288,
        height=952,
        map_width=1288,
        map_height=952,
        description="Claude exact zero-resample 28x28 grid (46x34 = 1564 patches, 1.23 MP)",
    ),
    ProviderProfile.CLAUDE_HIGH: CanvasSpec(
        profile=ProviderProfile.CLAUDE_HIGH,
        width=2576,
        height=1456,
        map_width=2576,
        map_height=1456,
        description="Claude 4.7+ exact zero-resample 28x28 grid (92x52 = 4784 patches)",
    ),
    ProviderProfile.OPENAI: CanvasSpec(
        profile=ProviderProfile.OPENAI,
        width=1024,
        height=768,
        map_width=1536,
        map_height=1024,
        description="OpenAI tile mode exact 1:1 pixels (1024x768 -> 4 tiles = 765 tokens)",
    ),
    ProviderProfile.OPENAI_PATCH: CanvasSpec(
        profile=ProviderProfile.OPENAI_PATCH,
        width=1536,
        height=1024,
        map_width=1536,
        map_height=1024,
        description="OpenAI 32x32 patch grid exact (48x32 = 1536 patches, zero downscale)",
    ),
    ProviderProfile.GEMINI: CanvasSpec(
        profile=ProviderProfile.GEMINI,
        width=1536,
        height=1024,
        map_width=1536,
        map_height=1024,
        description="Gemini crisp 1:1 canvas (avoids 4K/8K host downscale blur; ~1100 image tokens)",
    ),
    ProviderProfile.AUTO: CanvasSpec(
        profile=ProviderProfile.AUTO,
        width=1288,
        height=952,
        map_width=1288,
        map_height=952,
        description="Cross-provider exact zero-resample default (1564 Claude / 1200 OpenAI-patch / 1100 Gemini)",
    ),
}


def get_canvas_spec(profile: ProviderProfile) -> CanvasSpec:
    return PROVIDER_CANVASES.get(profile, PROVIDER_CANVASES[ProviderProfile.AUTO])


def estimate_image_tokens(width: int, height: int, profile: ProviderProfile) -> int:
    """Return accurate provider vision token cost for an image of (width, height)."""
    if width <= 0 or height <= 0:
        return 0

    if profile == ProviderProfile.CLAUDE or profile == ProviderProfile.AUTO:
        scale = min(1.0, 1568.0 / max(width, height))
        w = max(1, int(round(width * scale)))
        h = max(1, int(round(height * scale)))
        patches = math.ceil(w / 28) * math.ceil(h / 28)
        if patches > 1568:
            shrink = math.sqrt(1568.0 / patches)
            w = max(1, int(math.floor(w * shrink)))
            h = max(1, int(math.floor(h * shrink)))
            patches = min(1568, math.ceil(w / 28) * math.ceil(h / 28))
        return patches

    if profile == ProviderProfile.CLAUDE_HIGH:
        scale = min(1.0, 2576.0 / max(width, height))
        w = max(1, int(round(width * scale)))
        h = max(1, int(round(height * scale)))
        patches = math.ceil(w / 28) * math.ceil(h / 28)
        if patches > 4784:
            shrink = math.sqrt(4784.0 / patches)
            w = max(1, int(math.floor(w * shrink)))
            h = max(1, int(math.floor(h * shrink)))
            patches = min(4784, math.ceil(w / 28) * math.ceil(h / 28))
        return patches

    if profile == ProviderProfile.OPENAI:
        s1 = min(1.0, 2048.0 / max(width, height))
        w, h = width * s1, height * s1
        s2 = min(1.0, 768.0 / min(w, h))
        w, h = max(1.0, w * s2), max(1.0, h * s2)
        tiles = math.ceil(w / 512.0) * math.ceil(h / 512.0)
        return 85 + 170 * tiles

    if profile == ProviderProfile.OPENAI_PATCH:
        patches = math.ceil(width / 32) * math.ceil(height / 32)
        return min(1536, patches)

    if profile == ProviderProfile.GEMINI:
        return 1100

    return 1100


def estimate_all_providers(images: list[tuple[int, int]]) -> dict[str, int]:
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

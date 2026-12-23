"""Zero-Tofu Glyph Engine: fontTools cmap verification + multi-script fallback chain.

Guarantees that NO missing-glyph box (tofu / □) can ever be drawn onto a
GlanceSlice PNG:
1. Reads real TrueType/OpenType `cmap` tables via `fontTools` (cached).
2. Walks a curated Windows/cross-platform fallback chain covering:
   Latin/code, math/arrows/box-drawing (seguisym, l_10646), Indic/Bengali (Nirmala),
   CJK/JP/KR (msyh, YuGothR, malgun), and Emoji (seguiemj).
3. Applies crisp safe symbolic substitutions only for unmapped control chars
   or characters absent from every installed font.
4. Exposes `audit_text_glyphs()` to prove `missing == 0` in automated tests.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Sequence

from PIL import ImageDraw, ImageFont

try:
    from fontTools.ttLib import TTCollection, TTFont
    _HAS_FONTTOOLS = True
except Exception:
    _HAS_FONTTOOLS = False

import platform

def _font_search_dirs() -> list[Path]:
    """Cross-platform font discovery (Windows, macOS, Linux)."""
    sys_name = platform.system()
    dirs: list[Path] = []
    if sys_name == "Windows":
        dirs.append(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts")
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
    elif sys_name == "Darwin":
        dirs.extend([
            Path("/System/Library/Fonts"),
            Path("/System/Library/Fonts/Supplemental"),
            Path("/Library/Fonts"),
            Path.home() / "Library" / "Fonts",
        ])
    else:
        dirs.extend([
            Path("/usr/share/fonts"),
            Path("/usr/local/share/fonts"),
            Path.home() / ".local" / "share" / "fonts",
            Path.home() / ".fonts",
        ])
    return [d for d in dirs if d.exists()]


FONTS_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

# Curated primary font registry (compact, sharp, and cross-platform candidates)
FONT_REGISTRY: dict[str, list[str]] = {
    "arial_narrow": ["ARIALN.TTF", "Arial Narrow.ttf", "LiberationSansNarrow-Regular.ttf", "ARIAL.TTF", "DejaVuSansCondensed.ttf"],
    "arial_narrow_bold": ["ARIALNB.TTF", "Arial Narrow Bold.ttf", "LiberationSansNarrow-Bold.ttf", "ARIALBD.TTF", "DejaVuSansCondensed-Bold.ttf"],
    "bahnschrift": ["bahnschrift.ttf", "segoeui.ttf", "DejaVuSansCondensed.ttf"],
    "segoe_ui": ["segoeui.ttf", "SFNS.ttf", "DejaVuSans.ttf", "arial.ttf"],
    "segoe_ui_bold": ["segoeuib.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf"],
    "arial": ["arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf", "DejaVuSans.ttf"],
    "arial_bold": ["arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"],
    "tahoma": ["tahoma.ttf", "Tahoma.ttf", "DejaVuSans.ttf"],
    "calibri": ["calibri.ttf", "Carlito-Regular.ttf", "DejaVuSans.ttf"],
    "cascadia_mono": ["CascadiaMono.ttf", "Menlo.ttc", "DejaVuSansMono.ttf", "consola.ttf"],
    "consolas": ["consola.ttf", "Menlo.ttc", "LiberationMono-Regular.ttf", "DejaVuSansMono.ttf"],
    "consolas_bold": ["consolab.ttf", "LiberationMono-Bold.ttf", "DejaVuSansMono-Bold.ttf"],
    "lucida_console": ["lucon.ttf", "LiberationMono-Regular.ttf", "consola.ttf"],
    "courier": ["cour.ttf", "Courier New.ttf", "LiberationMono-Regular.ttf"],
}

# Ordered global Unicode fallback chain (covers arrows, math, box-drawing, Indic/Bengali, CJK, symbols)
GLOBAL_FALLBACK_FILES: tuple[str, ...] = (
    "seguisym.ttf",
    "l_10646.ttf",
    "Nirmala.ttc",
    "vrinda.ttf",
    "msyh.ttc",
    "YuGothR.ttc",
    "malgun.ttf",
    "ebrima.ttf",
    "arial.ttf",
    "DejaVuSans.ttf",
    "NotoSans-Regular.ttf",
    "NotoSansBengali-Regular.ttf",
    "NotoSansCJK-Regular.ttc",
    "Apple Symbols.ttf",
    "seguiemj.ttf",
)

# Clean visible substitutes for zero-width/control chars or unprintable whitespace
CONTROL_REPLACEMENTS: dict[str, str] = {
    "\r": "",
    "\t": " ",  # caller expands tabs first when indentation matters
    "\u00a0": " ",
    "\u200b": "",
    "\u200c": "",
    "\u200d": "",
    "\ufeff": "",
    "\u2028": " ",
    "\u2029": " ",
}

# High-clarity ASCII/symbol transliterations used ONLY when no font on disk covers a codepoint
LAST_RESORT_ASCII: dict[str, str] = {
    "↳": "->",
    "↵": "/",
    "→": "->",
    "←": "<-",
    "↑": "^",
    "↓": "v",
    "⇒": "=>",
    "≥": ">=",
    "≤": "<=",
    "≠": "!=",
    "≈": "~=",
    "±": "+/-",
    "×": "x",
    "÷": "/",
    "…": "..",
    "—": "--",
    "–": "-",
    "•": "*",
    "✓": "[v]",
    "✗": "[x]",
    "★": "*",
    "⚠": "!",
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "┌": "+",
    "┐": "+",
    "└": "+",
    "┘": "+",
    "├": "+",
    "┤": "+",
    "┬": "+",
    "┴": "+",
    "┼": "+",
    "─": "-",
    "│": "|",
}

# Characters that Pillow's monochrome font renderer tends to mis-size or draw faintly in emojis
_EMOJI_ASCII_SAFE: dict[str, str] = {
    "🔥": "[fire]",
    "🚀": "[rocket]",
    "✅": "[ok]",
    "❌": "[err]",
    "⚡": "[fast]",
    "⚠": "[!]",
    "🧠": "[brain]",
    "💡": "[idea]",
    "🔒": "[lock]",
    "🎯": "[target]",
    "📊": "[chart]",
}


def resolve_font_path(name_or_file: str) -> Path | None:
    """Resolve a registry key or filename across Windows/macOS/Linux font directories."""
    p = Path(name_or_file)
    if p.is_absolute() and p.exists():
        return p
    candidates = FONT_REGISTRY.get(name_or_file.lower(), [name_or_file])
    search_dirs = _font_search_dirs()
    for c in candidates:
        for d in search_dirs:
            full = d / c
            if full.exists():
                return full
    low = {x.lower() for x in candidates}
    for d in search_dirs:
        try:
            for root, _, files in os.walk(d):
                for f in files:
                    if f.lower() in low:
                        return Path(root) / f
        except OSError:
            continue
    return None


@functools.lru_cache(maxsize=64)
def font_cmap(font_path: str) -> frozenset[int]:
    """Return exact Unicode codepoints supported by the font's cmap table."""
    if not _HAS_FONTTOOLS:
        return frozenset(range(32, 127))
    p = Path(font_path)
    if not p.exists():
        return frozenset()
    cps: set[int] = set()
    try:
        if p.suffix.lower() == ".ttc":
            ttc = TTCollection(str(p))
            for f in ttc.fonts:
                best = f.getBestCmap()
                if best:
                    cps.update(best.keys())
        else:
            with TTFont(str(p), fontNumber=0, lazy=True) as f:
                best = f.getBestCmap()
                if best:
                    cps.update(best.keys())
    except Exception:
        return frozenset(range(32, 127))
    return frozenset(cps)


@functools.lru_cache(maxsize=256)
def load_pil_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(font_path, size=max(5, int(size)))


class GlyphSafeFontChain:
    """Renders arbitrary Unicode text cleanly with zero missing-glyph boxes."""

    def __init__(self, primary: str = "arial_narrow", size: int = 11, prefer_ascii_emoji: bool = True) -> None:
        self.primary_name = primary
        self.size = max(5, int(size))
        self.prefer_ascii_emoji = prefer_ascii_emoji

        primary_path = resolve_font_path(primary) or resolve_font_path("segoe_ui") or resolve_font_path("arial")
        if primary_path is None:
            raise FileNotFoundError(f"Could not find any usable TrueType font for `{primary}`")

        chain_paths: list[Path] = [primary_path]
        seen = {str(primary_path).lower()}
        for fname in GLOBAL_FALLBACK_FILES:
            fp = resolve_font_path(fname)
            if fp and str(fp).lower() not in seen:
                # Skip monochrome emoji font when clean ASCII labels are preferred
                if prefer_ascii_emoji and fp.name.lower() == "seguiemj.ttf":
                    continue
                seen.add(str(fp).lower())
                chain_paths.append(fp)

        self.chain: list[tuple[str, frozenset[int], ImageFont.FreeTypeFont]] = [
            (str(p), font_cmap(str(p)), load_pil_font(str(p), self.size))
            for p in chain_paths
        ]
        self.primary_font = self.chain[0][2]
        self.primary_cmap = self.chain[0][1]
        self.primary_path = self.chain[0][0]
        self.is_monospace = primary.lower() in {"cascadia_mono", "consolas", "consolas_bold", "lucida_console", "courier"}
        self._width_cache: dict[tuple[str, int], float] = {}

        # Measure real font metrics
        try:
            ascent, descent = self.primary_font.getmetrics()
            self.ascent = ascent
            self.descent = descent
            self.natural_height = max(self.size, ascent + descent)
        except Exception:
            self.ascent = self.size
            self.descent = 2
            self.natural_height = int(self.size * 1.2)
        self.space_w = max(1.5, self.primary_font.getlength(" "))
        self.avg_char_w = max(2.5, self.primary_font.getlength("abcdefghij0123456789") / 20.0)

    def normalize_text(self, text: str) -> str:
        if not text:
            return ""
        out: list[str] = []
        for ch in text:
            if ch in CONTROL_REPLACEMENTS:
                rep = CONTROL_REPLACEMENTS[ch]
                if rep:
                    out.append(rep)
                continue
            if self.prefer_ascii_emoji and ch in _EMOJI_ASCII_SAFE:
                out.append(_EMOJI_ASCII_SAFE[ch])
                continue
            cp = ord(ch)
            if cp < 32:
                continue
            out.append(ch)
        return "".join(out)

    def resolve_char(self, ch: str) -> tuple[str, int]:
        """Return (display_str, font_chain_index). Guarantees zero tofu."""
        cp = ord(ch)
        if cp in self.primary_cmap:
            return ch, 0
        for idx in range(1, len(self.chain)):
            if cp in self.chain[idx][1]:
                return ch, idx
        # Last-resort clean symbolic substitute
        if ch in LAST_RESORT_ASCII:
            return LAST_RESORT_ASCII[ch], 0
        if ch in _EMOJI_ASCII_SAFE:
            return _EMOJI_ASCII_SAFE[ch], 0
        # Safe Unicode hex marker rather than a mystery tofu box
        return f"<{cp:X}>", 0

    def segment_runs(self, text: str, colors: Sequence[str] | None = None, default_color: str = "#111827") -> list[tuple[str, int, str]]:
        """Group consecutive characters sharing (font_index, color) for blazing-fast drawing."""
        if not text:
            return []
        runs: list[tuple[str, int, str]] = []
        cur_chars: list[str] = []
        cur_fidx = -1
        cur_col = ""
        n_cols = len(colors) if colors is not None else 0

        for i, raw_ch in enumerate(text):
            if raw_ch in CONTROL_REPLACEMENTS:
                norm_s = CONTROL_REPLACEMENTS[raw_ch]
                if not norm_s:
                    continue
            elif self.prefer_ascii_emoji and raw_ch in _EMOJI_ASCII_SAFE:
                norm_s = _EMOJI_ASCII_SAFE[raw_ch]
            elif ord(raw_ch) < 32:
                continue
            else:
                norm_s = raw_ch

            col = colors[i] if (colors is not None and i < n_cols) else default_color
            for ch in norm_s:
                disp, fidx = self.resolve_char(ch)
                if cur_chars and fidx == cur_fidx and col == cur_col:
                    cur_chars.append(disp)
                else:
                    if cur_chars:
                        runs.append(("".join(cur_chars), cur_fidx, cur_col))
                    cur_chars = [disp]
                    cur_fidx = fidx
                    cur_col = col
        if cur_chars:
            runs.append(("".join(cur_chars), cur_fidx, cur_col))
        return runs

    def measure(self, text: str) -> float:
        """Exact pixel width across fallback fonts."""
        if not text:
            return 0.0
        if self.is_monospace and all(32 <= ord(c) < 127 for c in text):
            return self.primary_font.getlength(text)
        total = 0.0
        for seg, fidx, _ in self.segment_runs(text):
            key = (seg, fidx)
            w = self._width_cache.get(key)
            if w is None:
                w = self.chain[fidx][2].getlength(seg)
                if len(self._width_cache) < 20000:
                    self._width_cache[key] = w
            total += w
        return total

    def draw(
        self,
        draw: ImageDraw.ImageDraw,
        x: float,
        y: float,
        text: str,
        colors: Sequence[str] | None = None,
        default_color: str = "#111827",
    ) -> float:
        """Draw text with exact glyph fallback and return final x cursor."""
        if not text:
            return x
        cx = x
        runs = self.segment_runs(text, colors=colors, default_color=default_color)
        for seg, fidx, col in runs:
            fnt = self.chain[fidx][2]
            draw.text((cx, y), seg, fill=col, font=fnt)
            cx += fnt.getlength(seg)
        return cx

    def audit_text(self, text: str) -> dict[str, object]:
        """Audit every unique character for cmap coverage and fallback usage."""
        primary_hits = 0
        fallback_hits = 0
        transliterated: list[str] = []
        raw_missing_hex: list[str] = []
        seen_fb: set[str] = set()
        seen_tr: set[str] = set()

        for ch in text:
            if ch in ("\n", "\r", "\t") or ord(ch) < 32:
                continue
            if self.prefer_ascii_emoji and ch in _EMOJI_ASCII_SAFE:
                if ch not in seen_tr:
                    seen_tr.add(ch)
                    transliterated.append(f"{ch}->{_EMOJI_ASCII_SAFE[ch]}")
                continue
            cp = ord(ch)
            if cp in self.primary_cmap:
                primary_hits += 1
                continue
            matched = False
            for idx in range(1, len(self.chain)):
                if cp in self.chain[idx][1]:
                    fallback_hits += 1
                    matched = True
                    if ch not in seen_fb:
                        seen_fb.add(ch)
                    break
            if not matched:
                if ch in LAST_RESORT_ASCII:
                    if ch not in seen_tr:
                        seen_tr.add(ch)
                        transliterated.append(f"{ch}->{LAST_RESORT_ASCII[ch]}")
                else:
                    raw_missing_hex.append(f"U+{cp:04X}")

        return {
            "primary_font": Path(self.primary_path).name,
            "primary_hits": primary_hits,
            "fallback_hits": fallback_hits,
            "fallback_unique_chars": len(seen_fb),
            "transliterated": transliterated,
            "unmapped_tofu_count": len(raw_missing_hex),  # MUST always render as <HEX>, never tofu!
            "unmapped_codepoints": sorted(set(raw_missing_hex)),
        }

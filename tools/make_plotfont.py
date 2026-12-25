"""Writes src/labharness/data/plotfont.json: DejaVu Sans (regular and bold) as anti-aliased glyph pictures, the
letters Kelvin's own plots are drawn with (pictures.py). Kelvin needs no font or image library to draw a plot; this
tool does, once, when the letters change:

    python tools/make_plotfont.py [path/to/DejaVuSans.ttf]

It needs Pillow with FreeType. Without a path it takes the DejaVu Sans that matplotlib brings."""
from __future__ import annotations

import base64
import json
import sys
import zlib
from pathlib import Path

EM = 64   # the glyphs' size in pixels: plots scale them down (pictures.py), never far up
# what a plot's labels say: ASCII, units, Greek, super- and subscripts, a few accented names
CHARS = ("".join(chr(c) for c in range(32, 127)) + "µ°±×·÷−–—…‰²³¹⁰⁴⁵⁶⁷⁸⁹⁺⁻₀₁₂₃₄₅₆₇₈₉√∞≈≠≤≥∑∫∂∇←→↑↓ÅÄÖÜåäöüéèêëàâçñóôúßøæ"
         "ΓΔΘΛΞΠΣΦΨΩαβγδεζηθικλμνξπρστυφχψω€£'‘’“”"
         # the math a physicist's label writes: exp ⊗ IRF, ∝, ħ, ‖, ∆ and Ω as their own code points (Kenji, F014)
         "⊗⊕⊙∝∼≡∓∥ħℏ∈∆Ωℓ⁄")
OUT = Path(__file__).resolve().parents[1] / "src" / "labharness" / "data" / "plotfont.json"


def _face(path: Path) -> dict:
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(str(path), EM)
    glyphs, blob = [], bytearray()
    for c in dict.fromkeys(CHARS):
        if c != " " and font.getmask(c).getbbox() is None:
            continue   # not in this font: drawn as "?"
        adv = font.getlength(c)
        left, top, right, bottom = font.getbbox(c, anchor="ls")   # from the pen, on the baseline (y down)
        w, h = max(0, right - left), max(0, bottom - top)
        if w and h:
            img = Image.new("L", (w, h), 0)
            ImageDraw.Draw(img).text((-left, -top), c, fill=255, font=font, anchor="ls")
            data = img.tobytes()
        else:
            data = b""
        glyphs.append([c, round(adv, 2), left, top, w, h, len(blob)])
        blob += data
    return {"glyphs": glyphs, "coverage": base64.b64encode(zlib.compress(bytes(blob), 9)).decode("ascii")}


def main() -> None:
    if len(sys.argv) > 1:
        regular = Path(sys.argv[1])
    else:
        import matplotlib
        regular = Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"
    bold = regular.with_name(regular.stem + "-Bold.ttf")
    license_text = (regular.parent / "LICENSE_DEJAVU").read_text(encoding="utf-8") \
        if (regular.parent / "LICENSE_DEJAVU").exists() else ""
    out = {"font": "DejaVu Sans", "em": EM,
           "about": "Glyph pictures of DejaVu Sans for Kelvin's plots (tools/make_plotfont.py): each glyph is "
                    "[char, advance, left, top, width, height, offset], its coverage w*h bytes at offset in the "
                    "zlib-compressed, base64 coverage; left and top from the pen on the baseline, y down.",
           "license": license_text,
           "regular": _face(regular), "bold": _face(bold)}
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("%s: %d kB" % (OUT, OUT.stat().st_size // 1024))


if __name__ == "__main__":
    main()

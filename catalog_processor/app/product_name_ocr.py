"""OCR for catalogue pages whose text is vector-outlined or rasterised.

Primary reader for pages without an embedded text layer (e.g. the European
2025 catalogue). Uses the ``tesseract`` command line binary (no extra Python
dependency): crops are rendered from the PDF at high DPI, review marks drawn
in test PDFs (red ovals) are masked out, and the TSV output gives per-word
confidences.

No network access, no Google/ERP calls.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import pymupdf


@dataclass
class OcrResult:
    text: str
    confidence: float            # 0..1 (mean word confidence, 0 when nothing read)
    words: List[str] = field(default_factory=list)
    psm: int = 7
    variant: str = "plain"       # which preprocessing produced it


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def render_crop(page: "pymupdf.Page", bbox: Sequence[float], dpi: int = 300):
    """Render a page region to a PIL image."""
    from PIL import Image
    rect = pymupdf.Rect(*bbox) & page.rect
    pix = page.get_pixmap(clip=rect, dpi=dpi, alpha=False)
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")


def suppress_red_marks(img):
    """Whiten strongly red pixels (review ovals drawn on the *_RED_MARK_TEST
    PDFs) so they do not break the OCR of the text they surround."""
    import numpy as np
    from PIL import Image
    a = np.asarray(img).astype("int16")
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    red = (r > 150) & (g < 110) & (b < 110) & (r - g > 70)
    # dilate by one pixel so anti-aliased red edges disappear too
    red = red | np.roll(red, 1, 0) | np.roll(red, -1, 0) | np.roll(red, 1, 1) | np.roll(red, -1, 1)
    a[red] = 255
    return Image.fromarray(a.astype("uint8"))


def ink_fraction(img, threshold: int = 140) -> float:
    """Share of dark pixels (used to decide whether a label strip has text)."""
    import numpy as np
    g = np.asarray(img.convert("L"))
    return float((g < threshold).mean())


def _prepare(img, variant: str):
    from PIL import Image, ImageOps
    import numpy as np
    g = ImageOps.grayscale(img)
    g = ImageOps.expand(g, border=24, fill=255)
    if variant == "binarized":
        a = np.asarray(g)
        thr = max(60, min(200, int(a.mean() * 0.75)))
        g = Image.fromarray(((a > thr) * 255).astype("uint8"))
    elif variant == "autocontrast":
        g = ImageOps.autocontrast(g, cutoff=2)
    return g


def _run_tesseract(img, psm: int, whitelist: Optional[str]) -> OcrResult:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    cmd = ["tesseract", "stdin", "stdout", "--psm", str(psm), "-l", "eng",
           "-c", "preserve_interword_spaces=1"]
    if whitelist:
        cmd += ["-c", f"tessedit_char_whitelist={whitelist}"]
    cmd.append("tsv")
    proc = subprocess.run(cmd, input=buf.getvalue(), capture_output=True, timeout=60)
    words, confs, line_words = [], [], []
    for row in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        txt = cols[11].strip()
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        keep_symbol = bool(whitelist) and txt in whitelist and txt.strip() != ""   # e.g. the "/" in "MATT / GLOSSY"
        if txt and conf >= 25 and (re.search(r"[A-Za-z0-9]", txt) or keep_symbol):   # drop noise words
            words.append(txt)
            confs.append(conf)
    text = " ".join(words)
    mean = (sum(confs) / len(confs) / 100.0) if confs else 0.0
    return OcrResult(text=text, confidence=round(mean, 3), words=words, psm=psm)


def read_text(
    img,
    psm: int = 7,
    whitelist: Optional[str] = None,
    scale: float = 1.0,
    plausible=None,
) -> OcrResult:
    """OCR one crop, trying a few preprocessing variants and keeping the best.

    ``plausible`` is an optional predicate(text)->bool; a plausible read always
    beats an implausible one, then higher confidence wins.
    """
    if not tesseract_available():
        return OcrResult(text="", confidence=0.0, variant="tesseract_missing")
    if scale != 1.0:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    best: Optional[OcrResult] = None
    for variant in ("plain", "autocontrast", "binarized"):
        prepared = _prepare(img, variant)
        res = _run_tesseract(prepared, psm, whitelist)
        res.variant = variant
        ok = bool(res.text) and (plausible(res.text) if plausible else True)
        key = (ok, res.confidence)
        if best is None or key > best_key:  # type: ignore[has-type]
            best, best_key = res, key       # type: ignore[has-type]
    return best  # type: ignore[return-value]


# ---- plausibility predicates for the different label kinds ---------------

_NAME_RE = re.compile(r"^[A-Za-z0-9&'.\- ]{3,40}$")
_SIZE_RE = re.compile(r"^\s*\d{2,4}\s*[xX×]\s*\d{2,4}\s*(mm)?\s*$", re.I)
_THICK_RE = re.compile(r"^\s*\d{1,2}(\.\d+)?\s*mm\s*$", re.I)


def plausible_name(text: str) -> bool:
    t = (text or "").strip()
    letters = re.findall(r"[A-Za-z]", t)
    if not _NAME_RE.match(t) or len(letters) < 3:
        return False
    tokens = t.split()
    # a lone-letter token run such as "A B" is a swatch tag, not a name
    return not all(len(tok) == 1 for tok in tokens)


def plausible_size(text: str) -> bool:
    return bool(_SIZE_RE.match(text or ""))


def plausible_thickness(text: str) -> bool:
    return bool(_THICK_RE.match(text or ""))


def plausible_finish(text: str) -> bool:
    t = (text or "").strip()
    return bool(re.fullmatch(r"[A-Za-z /]{3,24}", t))

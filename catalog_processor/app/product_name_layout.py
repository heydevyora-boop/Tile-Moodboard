"""Read-only page model: text spans with coordinates + image rectangles.

Opens the PDF with PyMuPDF only. It does NOT use or import the existing
extraction pipeline (``image_extractor.py`` etc.) and never writes into any
existing output folder; exported tile images go to a caller-supplied staging
directory.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import pymupdf

from app.product_name_normalizer import clean_ws


@dataclass
class Span:
    text: str
    bbox: Tuple[float, float, float, float]
    size: float
    font: str
    color: int

    @property
    def x0(self): return self.bbox[0]
    @property
    def y0(self): return self.bbox[1]
    @property
    def x1(self): return self.bbox[2]
    @property
    def y1(self): return self.bbox[3]
    @property
    def cx(self): return (self.bbox[0] + self.bbox[2]) / 2


@dataclass
class ImageRef:
    xref: int
    bbox: Tuple[float, float, float, float]
    width_px: int
    height_px: int
    has_smask: bool = False

    @property
    def w(self): return self.bbox[2] - self.bbox[0]
    @property
    def h(self): return self.bbox[3] - self.bbox[1]
    @property
    def area(self): return max(self.w, 0) * max(self.h, 0)


@dataclass
class ImageGroup:
    """One logical tile: either a single image placement or several
    placements of the same xref (a swatch drawn as halves), union bbox."""
    xref: int
    bbox: Tuple[float, float, float, float]
    members: List[ImageRef]
    width_px: int
    height_px: int

    @property
    def x0(self): return self.bbox[0]
    @property
    def y0(self): return self.bbox[1]
    @property
    def x1(self): return self.bbox[2]
    @property
    def y1(self): return self.bbox[3]
    @property
    def cx(self): return (self.bbox[0] + self.bbox[2]) / 2


@dataclass
class PageModel:
    page_no: int                       # 1-based
    width: float
    height: float
    spans: List[Span] = field(default_factory=list)
    images: List[ImageRef] = field(default_factory=list)

    @property
    def has_text(self) -> bool:
        return any(s.text.strip() for s in self.spans)

    def text(self) -> str:
        return "\n".join(s.text for s in self.spans)

    def spans_in(self, x0, y0, x1, y1) -> List[Span]:
        return [s for s in self.spans
                if s.x1 >= x0 and s.x0 <= x1 and s.y1 >= y0 and s.y0 <= y1]


def load_page_model(doc: "pymupdf.Document", page_no: int) -> PageModel:
    page = doc[page_no - 1]
    model = PageModel(page_no=page_no, width=page.rect.width, height=page.rect.height)
    for b in page.get_text("dict")["blocks"]:
        if b.get("type"):
            continue
        for line in b["lines"]:
            for s in line["spans"]:
                if s["text"].strip():
                    model.spans.append(Span(
                        text=s["text"], bbox=tuple(s["bbox"]), size=float(s["size"]),
                        font=s.get("font", ""), color=int(s.get("color", 0))))
    smask_cache: Dict[int, bool] = {}
    for info in page.get_image_info(xrefs=True):
        xref = info["xref"]
        if xref not in smask_cache:
            try:
                smask_cache[xref] = bool(doc.extract_image(xref).get("smask"))
            except Exception:
                smask_cache[xref] = False
        model.images.append(ImageRef(
            xref=xref, bbox=tuple(info["bbox"]),
            width_px=int(info["width"]), height_px=int(info["height"]),
            has_smask=smask_cache[xref]))
    return model


def join_spans_reading_order(spans: Sequence[Span]) -> str:
    """Join spans top->bottom, then left->right, adding a space between spans
    on the same line only when they do not touch."""
    if not spans:
        return ""
    ordered = sorted(spans, key=lambda s: (round(s.y0 / 4), s.x0))
    out: List[str] = []
    prev: Optional[Span] = None
    for s in ordered:
        if prev is not None:
            same_line = abs(s.y0 - prev.y0) < 4
            if same_line:
                gap = s.x0 - prev.x1
                if gap > 1.0 and not out[-1].endswith(" ") and not s.text.startswith(" "):
                    out.append(" ")
            else:
                out.append(" ")
        out.append(s.text)
        prev = s
    return clean_ws("".join(out))


# ---- tile selection -------------------------------------------------------

def select_tile_groups(
    model: PageModel,
    min_px: int = 250,
    min_pt: float = 20.0,
    max_area_frac: float = 0.30,
    merge_same_xref: bool = False,
) -> List[ImageGroup]:
    """Pick tile-like images: big enough in pixels, not a full-page scene.

    ``merge_same_xref`` groups several placements of one xref into a single
    tile (used for the European swatches drawn as two half images).
    Result is ordered top->bottom, left->right (row bands of 30 pt).
    """
    page_area = model.width * model.height
    cands = [im for im in model.images
             if min(im.width_px, im.height_px) >= min_px
             and min(im.w, im.h) >= min_pt
             and im.area / page_area <= max_area_frac]
    groups: List[ImageGroup] = []
    if merge_same_xref:
        by_xref: Dict[int, List[ImageRef]] = {}
        for im in cands:
            by_xref.setdefault(im.xref, []).append(im)
        for xref, ims in by_xref.items():
            bb = (min(i.bbox[0] for i in ims), min(i.bbox[1] for i in ims),
                  max(i.bbox[2] for i in ims), max(i.bbox[3] for i in ims))
            groups.append(ImageGroup(xref, bb, ims, ims[0].width_px, ims[0].height_px))
    else:
        seen = set()
        for im in cands:
            key = (im.xref, tuple(round(v) for v in im.bbox))
            if key in seen:
                continue
            seen.add(key)
            groups.append(ImageGroup(im.xref, im.bbox, [im], im.width_px, im.height_px))
    groups.sort(key=lambda g: (round(g.y0 / 30), g.x0))
    return groups


def select_swatch_clusters(
    model: PageModel,
    max_cx: float,
    min_pt: float = 6.0,
    max_area_frac: float = 0.30,
    touch_gap: float = 3.0,
    max_cross_overlap: float = 0.12,
) -> List[ImageGroup]:
    """Swatches built from several image placements (halves, strips, mosaics).

    Placements are merged into one swatch when their rectangles touch
    (gap <= ``touch_gap``) and EITHER they are the same image (a swatch drawn
    as two overlapping halves) OR they are different images that overlap by
    at most ``max_cross_overlap`` (adjacent mosaic strips). Heavily
    overlapping placements of *different* images belong to neighbouring
    swatches and are kept apart. Only placements whose centre is left of
    ``max_cx`` are considered (the right side holds the hero picture, icons
    and the spec table).
    """
    page_area = model.width * model.height
    ims = [im for im in model.images
           if im.area / page_area <= max_area_frac
           and min(im.w, im.h) >= min_pt
           and (im.bbox[0] + im.bbox[2]) / 2 < max_cx]
    n = len(ims)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def gap_and_overlap(a: ImageRef, b: ImageRef):
        dx = max(b.bbox[0] - a.bbox[2], a.bbox[0] - b.bbox[2], 0.0)
        dy = max(b.bbox[1] - a.bbox[3], a.bbox[1] - b.bbox[3], 0.0)
        ix = max(0.0, min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0]))
        iy = max(0.0, min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1]))
        inter = ix * iy
        return max(dx, dy), (inter / min(a.area, b.area) if min(a.area, b.area) else 0.0)

    for i in range(n):
        for j in range(i + 1, n):
            gap, ov = gap_and_overlap(ims[i], ims[j])
            if gap > touch_gap:
                continue
            if ims[i].xref == ims[j].xref or ov <= max_cross_overlap:
                parent[find(i)] = find(j)
    clusters: Dict[int, List[ImageRef]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(ims[i])
    groups: List[ImageGroup] = []
    for members in clusters.values():
        bb = (min(m.bbox[0] for m in members), min(m.bbox[1] for m in members),
              max(m.bbox[2] for m in members), max(m.bbox[3] for m in members))
        groups.append(ImageGroup(members[0].xref, bb, members, members[0].width_px, members[0].height_px))
    groups.sort(key=lambda g: (round(g.y0 / 30), g.x0))
    return groups


def scene_images(model: PageModel, min_area_frac: float = 0.30) -> List[ImageRef]:
    page_area = model.width * model.height
    return sorted([im for im in model.images if im.area / page_area >= min_area_frac],
                  key=lambda i: -i.area)


# ---- tile export ----------------------------------------------------------

def _dihedral(img, k: int):
    from PIL import Image
    ops = [
        lambda i: i,
        lambda i: i.transpose(Image.ROTATE_90),
        lambda i: i.transpose(Image.ROTATE_180),
        lambda i: i.transpose(Image.ROTATE_270),
        lambda i: i.transpose(Image.FLIP_LEFT_RIGHT),
        lambda i: i.transpose(Image.FLIP_TOP_BOTTOM),
        lambda i: i.transpose(Image.TRANSPOSE),
        lambda i: i.transpose(Image.TRANSVERSE),
    ]
    return ops[k](img)


def _small_gray(img, size=(48, 48)):
    import numpy as np
    return np.asarray(img.convert("L").resize(size), dtype="float32")


def _best_orientation(raw, clip) -> Tuple[int, float]:
    """Pick the dihedral transform of ``raw`` closest to the page rendering
    ``clip`` (what the reader actually sees). Returns (k, mean_abs_diff)."""
    import numpy as np
    ref = _small_gray(clip)
    best_k, best_d = 0, 1e9
    for k in range(8):
        cand = _small_gray(_dihedral(raw, k))
        d = float(np.mean(np.abs(cand - ref)))
        if d < best_d - 1e-6:
            best_k, best_d = k, d
    return best_k, best_d


def export_tile_image(
    doc: "pymupdf.Document",
    page_no: int,
    group: ImageGroup,
    out_dir: str,
    stem: str,
    clip_dpi: int = 200,
) -> Tuple[str, str, str]:
    """Write the tile into ``out_dir`` (never overwrites an existing file).

    Returns (path, source, note). ``source`` is "xref" when the original image
    bytes were used (re-oriented to match the page if the PDF draws it
    rotated) or "clip_render" when the tile had to be rendered from the page
    (images with soft masks, or swatches built from several placements).
    """
    from PIL import Image
    import io

    page = doc[page_no - 1]
    os.makedirs(out_dir, exist_ok=True)
    rect = pymupdf.Rect(*group.bbox) & page.rect
    clip_pix = page.get_pixmap(clip=rect, dpi=clip_dpi, alpha=False)
    clip_img = Image.open(io.BytesIO(clip_pix.tobytes("png"))).convert("RGB")

    single = len(group.members) == 1 and not group.members[0].has_smask
    if single:
        try:
            raw_bytes = doc.extract_image(group.xref)["image"]
            raw = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
            k, diff = _best_orientation(raw, clip_img)
            fixed = _dihedral(raw, k)
            path = os.path.join(out_dir, f"{stem}.jpg")
            _write_new(path, lambda f: fixed.save(f, "JPEG", quality=92))
            note = f"orientation_fix=dihedral{k};diff_vs_page={diff:.1f}" if k else f"diff_vs_page={diff:.1f}"
            return path, "xref", note
        except Exception as exc:  # fall through to the page render
            err = f"xref_failed:{type(exc).__name__}"
    else:
        err = "multi_placement_or_mask"
    path = os.path.join(out_dir, f"{stem}.png")
    _write_new(path, lambda f: clip_img.save(f, "PNG"))
    return path, "clip_render", err


def _write_new(path: str, writer) -> None:
    if os.path.exists(path):
        raise FileExistsError(f"refusing to overwrite existing file: {path}")
    with open(path, "xb") as f:
        writer(f)

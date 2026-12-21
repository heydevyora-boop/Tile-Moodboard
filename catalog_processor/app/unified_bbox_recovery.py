"""Recover the page placement of extracted images that carry no position (bbox).

The legacy extractor writes a bbox only for images it took straight from the PDF. A
region-recovered tile (a crop of an embedded image or of the rendered page) has none, so
the geometry join (app/unified_join.py) can never overlap it with a printed name.

A bbox is recovered ONLY when the pixels prove it:
  * the image is not flat colour (a flat crop matches anywhere, so it proves nothing);
  * it is found, by normalised cross-correlation, inside the render of one embedded-image
    placement of the same page with a score >= MIN_SCORE;
  * the window it covers is (almost) the whole placement (IoU with the placement >=
    MIN_PLACEMENT_IOU). A small crop of a larger photo is therefore never recovered;
  * the page is unrotated.
Anything else stays without a bbox and therefore stays needs_review. Nothing here reads a
caption or assigns a name: the recovered bbox only lets the existing geometry join test
overlap with the name records exactly as it does for every other image.

Pure and local: pymupdf + PIL + numpy only (no cv2, no network, no Gemini, no writes).
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

MIN_SCORE = 0.80            # NCC of the image inside the placement render (measured: true crops 0.90-0.98, non-matches <= 0.64)
MIN_PLACEMENT_IOU = 0.85    # the image must cover (almost) the whole placement
MIN_STD = 5.0               # grey-level standard deviation; below this the image is flat (measured: flat crops 0-4, real marble tiles >= 7)
BLUR_PX = 1.0               # Gaussian blur applied to both sides so resampling noise does not hide a true match
MIN_PLACEMENT_PT = 30.0     # ignore icons / slivers as candidate placements
ZOOM = 1.0
PAD_PT = 12.0
FRACTIONS = tuple(round(0.84 + 0.02 * i, 2) for i in range(15))   # image height / placement height


def _iou(a: Sequence[float], b: Sequence[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _ncc_best(page, tmpl) -> Tuple[float, Tuple[int, int]]:
    """Best normalised cross-correlation of `tmpl` inside `page` (2-D float arrays) via FFT."""
    import numpy as np
    ph, pw = page.shape
    th, tw = tmpl.shape
    if th > ph or tw > pw or th < 8 or tw < 8:
        return -1.0, (0, 0)
    n = th * tw
    t = tmpl - tmpl.mean()
    t_norm = float(np.sqrt((t * t).sum()))
    if t_norm < 1e-6:
        return -1.0, (0, 0)
    shape = (ph + th, pw + tw)
    corr = np.fft.irfft2(np.fft.rfft2(page, shape) * np.conj(np.fft.rfft2(t, shape)), shape)[: ph - th + 1, : pw - tw + 1]

    def _box(a):
        c = np.pad(a, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        return c[th:, tw:] - c[:-th, tw:] - c[th:, :-tw] + c[:-th, :-tw]

    s1, s2 = _box(page), _box(page * page)
    var = np.maximum(s2 - s1 * s1 / n, 1e-9)
    ncc = corr / (np.sqrt(var) * t_norm)
    iy, ix = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
    return float(ncc[iy, ix]), (int(ix), int(iy))


def _recover_one(page, gray_img, *, zoom: float = ZOOM) -> Optional[Dict[str, Any]]:
    import numpy as np
    import pymupdf
    from PIL import Image, ImageFilter

    placements: List[Tuple[float, float, float, float]] = []
    seen = set()
    for info in page.get_image_info(xrefs=True):
        b = tuple(round(float(v), 1) for v in info["bbox"])
        if b in seen:
            continue
        seen.add(b)
        if (b[2] - b[0]) >= MIN_PLACEMENT_PT and (b[3] - b[1]) >= MIN_PLACEMENT_PT:
            placements.append(b)
    best: Optional[Dict[str, Any]] = None
    iw, ih = gray_img.size
    for pl in placements:
        pw_, ph_ = pl[2] - pl[0], pl[3] - pl[1]
        clip = pymupdf.Rect(max(0.0, pl[0] - PAD_PT), max(0.0, pl[1] - PAD_PT),
                            min(page.rect.x1, pl[2] + PAD_PT), min(page.rect.y1, pl[3] + PAD_PT))
        pm = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False, colorspace=pymupdf.csGRAY)
        arr = np.asarray(Image.frombytes("L", (pm.w, pm.h), pm.samples).filter(ImageFilter.GaussianBlur(BLUR_PX)), dtype=np.float64)
        for f in FRACTIONS:
            th = int(round(f * ph_ * zoom))
            tw = int(round(iw * th / ih))
            if th < 8 or tw < 8 or th > arr.shape[0] or tw > arr.shape[1]:
                continue
            t = np.asarray(gray_img.resize((tw, th), Image.LANCZOS).filter(ImageFilter.GaussianBlur(BLUR_PX)), dtype=np.float64)
            score, (x, y) = _ncc_best(arr, t)
            if best is None or score > best["score"]:
                win = (clip.x0 + x / zoom, clip.y0 + y / zoom, clip.x0 + (x + tw) / zoom, clip.y0 + (y + th) / zoom)
                best = {"score": score, "placement": pl, "window": win, "fraction": f}
    if best is None:
        return None
    best["placement_iou"] = _iou(best["window"], best["placement"])
    return best


def recover_missing_bboxes(pdf_path: str, images: Sequence[Any], images_dir: str, *, min_score: float = MIN_SCORE,
                           min_placement_iou: float = MIN_PLACEMENT_IOU) -> Dict[str, Any]:
    """Fill `bboxes` of images that have none, in place. Returns a report; never raises.

    On success the image gets bboxes=[window], bbox_recovered=True and bbox_recovery_score=score.
    """
    report: Dict[str, Any] = {"checked": 0, "recovered": [], "not_recovered": [], "error": None}
    todo = [i for i in images if not getattr(i, "bboxes", None)]
    report["checked"] = len(todo)
    if not todo:
        return report
    try:
        import numpy as np          # noqa: F401
        import pymupdf
        from PIL import Image
        doc = pymupdf.open(pdf_path)
    except Exception as exc:        # noqa: BLE001 - recovery is optional; the join simply sees no bbox
        report["error"] = f"{type(exc).__name__}: {exc}"
        return report
    try:
        for img in todo:
            tag = f"p{img.original_page:03d}:i{img.image_index:02d}"
            try:
                if not (1 <= img.original_page <= len(doc)):
                    report["not_recovered"].append((tag, "page_out_of_range"))
                    continue
                page = doc[img.original_page - 1]
                if page.rotation:
                    report["not_recovered"].append((tag, "rotated_page"))
                    continue
                gray = Image.open(os.path.join(images_dir, img.file)).convert("L")
                import numpy as np
                if float(np.asarray(gray, dtype=np.float64).std()) < MIN_STD:
                    report["not_recovered"].append((tag, "flat_image"))
                    continue
                res = _recover_one(page, gray)
                if res is None:
                    report["not_recovered"].append((tag, "no_candidate_placement"))
                elif res["score"] < min_score:
                    report["not_recovered"].append((tag, f"low_score_{res['score']:.2f}"))
                elif res["placement_iou"] < min_placement_iou:
                    report["not_recovered"].append((tag, f"partial_crop_iou_{res['placement_iou']:.2f}"))
                else:
                    img.bboxes = [tuple(round(v, 2) for v in res["window"])]
                    img.bbox_recovered = True
                    img.bbox_recovery_score = round(res["score"], 3)
                    report["recovered"].append((tag, round(res["score"], 3), tuple(round(v, 1) for v in res["placement"])))
            except Exception as exc:    # noqa: BLE001
                report["not_recovered"].append((tag, f"{type(exc).__name__}"))
    finally:
        doc.close()
    return report

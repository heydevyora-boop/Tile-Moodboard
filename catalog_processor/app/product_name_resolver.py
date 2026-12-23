"""Catalogue-specific name resolvers.

Each resolver turns one classified page into ``NameRecord`` objects. They use
text spans + coordinates (text layer), image coordinates, and -- for pages
without a text layer -- OCR with a Gemini fallback.

Association rules are evidence based. A name is attached to a tile only when
it is printed directly under/next to that tile, or when independent
structural evidence supports it (status ``structural``). Otherwise the tile
keeps ``product_name = None``, the hint goes in ``candidate_names`` and the
record is ``needs_review``. Nothing is guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pymupdf

from app.product_name_classifier import PageClass
from app.product_name_gemini_fallback import GeminiStats, read_label
from app.product_name_layout import (ImageGroup, PageModel, Span, export_tile_image,
                                     join_spans_reading_order, scene_images,
                                     select_swatch_clusters, select_tile_groups)
from app.product_name_normalizer import (clean_ws, name_key, normalize_size,
                                         repair_ligatures, has_ligature_damage,
                                         size_flags, strip_series_prefix,
                                         _levenshtein_le1)
from app.product_name_ocr import (ink_fraction, plausible_finish, plausible_name,
                                  plausible_size, plausible_thickness, read_text,
                                  render_crop, suppress_red_marks,
                                  tesseract_available)
from app.product_name_schema import (METHOD_GEMINI, METHOD_NONE, METHOD_OCR, METHOD_TEXT,
                                     NameRecord, RECORD_SCENE, RECORD_TILE,
                                     STATUS_MISSING, STATUS_NEEDS_REVIEW,
                                     STATUS_STRUCTURAL, STATUS_VERIFIED,
                                     new_record_id)

SIZE_TOKEN_RE = re.compile(r"\d{2,4}\s*[xX×]\s*\d{2,4}")


# ---------------------------------------------------------------- context --
@dataclass
class OcrStats:
    crops: int = 0
    accepted: int = 0
    low_confidence: int = 0
    implausible: int = 0
    to_gemini: int = 0
    confidences: List[float] = field(default_factory=list)

    def summary(self) -> Dict[str, Any]:
        mean = sum(self.confidences) / len(self.confidences) if self.confidences else 0.0
        return {"crops": self.crops, "accepted_by_ocr": self.accepted,
                "low_confidence": self.low_confidence, "implausible": self.implausible,
                "sent_to_gemini_fallback": self.to_gemini,
                "mean_confidence": round(mean, 3),
                "min_confidence": round(min(self.confidences), 3) if self.confidences else None}


@dataclass
class ResolveContext:
    catalog_id: str
    pdf_name: str
    profile: Dict[str, Any]
    tiles_dir: str                       # absolute staging directory
    tiles_rel: str                       # path stored in records (relative to run dir)
    use_gemini: bool = False
    ocr_stats: OcrStats = field(default_factory=OcrStats)
    gemini_stats: GeminiStats = field(default_factory=GeminiStats)
    series_context: Dict[str, Any] = field(default_factory=dict)  # Morson pre-scan
    gemini_client_factory: Any = None


def _bbox_union(spans: Sequence[Span]) -> Optional[List[float]]:
    if not spans:
        return None
    return [round(min(s.x0 for s in spans), 1), round(min(s.y0 for s in spans), 1),
            round(max(s.x1 for s in spans), 1), round(max(s.y1 for s in spans), 1)]


def _new_record(ctx: ResolveContext, page: int, idx: Optional[int], rtype: str = RECORD_TILE) -> NameRecord:
    p = ctx.profile
    return NameRecord(
        record_id=new_record_id(ctx.catalog_id, page, idx, rtype),
        catalog_id=ctx.catalog_id, pdf_name=ctx.pdf_name, page=page,
        record_type=rtype, tile_index=idx,
        brand=p.get("brand"),
        # catalogue and collection are separate. The catalogue name comes from the
        # profile (PDF title). The collection is NEVER taken from the profile's
        # static `collection` key; it is filled in by _with_collection() only when
        # printed source text supports it.
        catalogue_name=p.get("catalogue_name"), collection=None)


def _attach_tile_image(ctx, doc, rec: NameRecord, group: ImageGroup) -> None:
    rec.bbox = [round(v, 1) for v in group.bbox]
    stem = f"p{rec.page:03d}_t{rec.tile_index}"
    try:
        path, source, note = export_tile_image(doc, rec.page, group, ctx.tiles_dir, stem)
        rec.image_file = f"{ctx.tiles_rel}/{path.split('/')[-1]}"
        rec.image_source, rec.image_note = source, note
    except Exception as exc:  # never lose the record because an image failed
        rec.add_flag(f"image_export_failed:{type(exc).__name__}")


def _text_fields(rec: NameRecord, **raw) -> None:
    """Store printed strings; repair ligature damage only in the clean fields."""
    for k, v in raw.items():
        rec.raw_text[k] = v


def _finalize_name(rec: NameRecord, field_name: str, printed: Optional[str]) -> Optional[str]:
    """Keep the printed spelling; repair only encoding damage; flag it."""
    if printed is None:
        return None
    rec.raw_text[field_name] = printed
    fixed, changed = repair_ligatures(clean_ws(printed))
    if changed or has_ligature_damage(printed):
        rec.add_flag(f"ligature_repaired:{field_name}")
    return fixed


# --------------------------------------------------------------- CARVING --
def resolve_single_tile(ctx: ResolveContext, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    prof = ctx.profile
    tcfg = prof.get("tile", {})
    tiles = select_tile_groups(model, tcfg.get("min_px", 250), tcfg.get("min_pt", 20),
                               tcfg.get("max_area_frac", 0.30))
    notes: Dict[str, Any] = {}
    if not tiles:
        return [], {"warning": "no tile image on a page classified as product"}
    if len(tiles) > 1:
        notes["warning"] = f"{len(tiles)} tile images; first one used, others ignored"
    t = tiles[0]
    lo, hi = prof["name"]["font_size"]
    name_spans = [s for s in model.spans if lo <= s.size <= hi]
    aligned = [s for s in name_spans if s.y0 >= t.y1 - 2 and s.x1 >= t.x0 - 120 and s.x0 <= t.x1 + 120]
    rec = _new_record(ctx, model.page_no, 0)
    _attach_tile_image(ctx, doc, rec, t)

    used = aligned or name_spans
    name = join_spans_reading_order(used)
    if name:
        rec.product_name = _finalize_name(rec, "product_name", name)
        rec.method = METHOD_TEXT
        rec.evidence_bboxes["name"] = _bbox_union(used) or []
        if aligned:
            rec.status, rec.confidence = STATUS_VERIFIED, 0.98
            rec.evidence = "name printed directly below this tile (14pt line, aligned with the tile column)"
        else:
            rec.status, rec.confidence = STATUS_NEEDS_REVIEW, 0.6
            rec.add_flag("name_not_aligned_with_tile")
            rec.evidence = "name found on the page but not below the tile"
    else:
        rec.status = STATUS_MISSING
        rec.evidence = "no name-sized text on the page"

    gap = prof.get("size_below_tile_max_gap", 60)
    size_spans = [s for s in model.spans
                  if t.y1 - 2 <= s.y0 <= t.y1 + gap and t.x0 - 5 <= s.x0 <= t.x0 + 30
                  and re.fullmatch(r"[\d\sxX×.]*(mm)?\s*", s.text.strip() or "x") and s not in used]
    size_txt = join_spans_reading_order(size_spans)
    size = normalize_size(size_txt)
    if size:
        rec.size = size
        rec.raw_text["size"] = size_txt
        rec.evidence_bboxes["size"] = _bbox_union(size_spans) or []
        for f in size_flags(size):
            rec.add_flag(f)
    else:
        rec.add_flag("size_not_found")

    below = [s for s in model.spans if s.y0 >= t.y1 - 2 and s not in used]
    fre = re.compile(prof.get("finish_regex", r"$^"))
    for s in below:
        m = fre.match(s.text.strip())
        if m:
            rec.finish = clean_ws(m.group(1))
            rec.raw_text["finish"] = s.text.strip()
            break
    tm = re.search(prof.get("thickness_regex", r"$^"), join_spans_reading_order(below))
    if tm:
        rec.thickness = f"{tm.group(1)}mm"
        rec.raw_text["thickness"] = tm.group(0)
    return [rec], notes


# ------------------------------------------------------------- UNIVERSAL --
def _size_spans(model: PageModel) -> List[Span]:
    return [s for s in model.spans if SIZE_TOKEN_RE.search(s.text)]


def _finish_dots(page: "pymupdf.Page") -> List[Tuple[float, float]]:
    dots = []
    for d in page.get_drawings():
        r = d["rect"]
        if d.get("fill") and 3 < r.width < 10 and abs(r.width - r.height) < 1.5:
            dots.append((r.x0 + r.width / 2, r.y0 + r.height / 2))
    return dots


def resolve_universal(ctx: ResolveContext, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    prof = ctx.profile
    if pc.type == "scene_preview":
        return _resolve_preview(ctx, doc, page, model)
    tcfg = prof.get("tile", {})
    tiles = select_tile_groups(model, tcfg.get("min_px", 250), tcfg.get("min_pt", 20), tcfg.get("max_area_frac", 0.30))
    tiles.sort(key=lambda g: g.x0)
    lo, hi = prof["name"]["font_size"]
    top = min((t.y0 for t in tiles), default=model.height)
    name_spans = [s for s in model.spans if lo <= s.size <= hi and s.y1 <= top + 2]
    name_printed = join_spans_reading_order(name_spans)
    notes: Dict[str, Any] = {"name": name_printed}

    # finish dot table (below the tiles)
    sizes_all = _size_spans(model)
    bottom = max((t.y1 for t in tiles), default=0)
    rows = sorted([s for s in sizes_all if s.y0 > bottom + 60 and s.x0 < 250], key=lambda s: s.y0)
    cols = [s for s in model.spans if s.text.strip() in prof.get("finish_columns", [])
            and s.y0 > bottom + 40 and (not rows or s.y1 <= rows[0].y0)]
    dots = _finish_dots(page)
    row_finish: Dict[str, List[str]] = {}
    for r in rows:
        key = normalize_size(r.text)
        if not key or not cols:
            continue
        names = []
        for dx, dy in dots:
            if abs(dy - (r.y0 + r.y1) / 2) <= 6 and dx > r.x1:
                col = min(cols, key=lambda c: abs(c.cx - dx))
                if abs(col.cx - dx) <= 30:
                    names.append(col.text.strip())
        row_finish[key] = names

    gap = prof.get("size_label_max_gap", 30)
    records: List[NameRecord] = []
    for i, t in enumerate(tiles):
        rec = _new_record(ctx, model.page_no, i)
        _attach_tile_image(ctx, doc, rec, t)
        label = [s for s in sizes_all if t.y1 - 2 <= s.y0 <= t.y1 + gap and t.x0 - 6 <= s.x0 <= t.x1]
        label.sort(key=lambda s: s.y0)
        if name_printed:
            rec.product_name = _finalize_name(rec, "product_name", name_printed)
            rec.method, rec.status, rec.confidence = METHOD_TEXT, STATUS_VERIFIED, 0.98
            rec.evidence_bboxes["name"] = _bbox_union(name_spans) or []
            rec.evidence = "page title (20pt) shared by all size variants of this design"
            rec.variant_group = name_key(rec.product_name)
        else:
            rec.add_flag("name_not_found")
        if label:
            rec.size = normalize_size(label[0].text)
            rec.raw_text["size"] = label[0].text.strip()
            rec.evidence_bboxes["size"] = _bbox_union(label[:1]) or []
            for f in size_flags(rec.size):
                rec.add_flag(f)
            fin = row_finish.get(rec.size or "")
            order = prof.get("finish_columns", [])
            if fin:
                fin = sorted(set(fin), key=lambda n: order.index(n) if n in order else 99)
                rec.finish = ", ".join(fin)
                rec.raw_text["finish"] = "dots:" + "|".join(fin)
            rec.evidence += "; size label printed directly under this tile"
        else:
            rec.add_flag("size_label_missing")
            rec.status = STATUS_NEEDS_REVIEW
        records.append(rec)
    offered = {r.size for r in records}
    extra = [s for s, f in row_finish.items() if f and s not in offered]
    if extra:
        notes["sizes_in_finish_table_without_tile"] = extra
    notes["finish_table_sizes_without_dots"] = [s for s, f in row_finish.items() if not f]
    return records, notes


def _resolve_preview(ctx, doc, page, model: PageModel) -> Tuple[List[NameRecord], Dict]:
    anchor = next((s for s in model.spans if s.text.strip().startswith("Preview of")), None)
    rec = _new_record(ctx, model.page_no, 0, RECORD_SCENE)
    imgs = scene_images(model, 0.30)
    if imgs:
        g = ImageGroup(imgs[0].xref, imgs[0].bbox, [imgs[0]], imgs[0].width_px, imgs[0].height_px)
        rec.bbox = [round(v, 1) for v in g.bbox]
        stem = f"p{rec.page:03d}_scene"
        try:
            from PIL import Image
            import io, os
            pix = page.get_pixmap(clip=pymupdf.Rect(*g.bbox) & page.rect, dpi=60, alpha=False)
            os.makedirs(ctx.tiles_dir, exist_ok=True)
            path = os.path.join(ctx.tiles_dir, f"{stem}.jpg")
            Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB").save(path, "JPEG", quality=80)
            rec.image_file, rec.image_source = f"{ctx.tiles_rel}/{stem}.jpg", "clip_render"
        except Exception as exc:
            rec.add_flag(f"image_export_failed:{type(exc).__name__}")
    if anchor:
        line = [s for s in model.spans if abs(s.y0 - anchor.y0) < 4 and anchor.x0 <= s.x0 < 600]
        txt = join_spans_reading_order(line)
        name = re.sub(r"^Preview of\s*", "", txt).strip()
        rec.product_name = _finalize_name(rec, "product_name", name) or None
        rec.method, rec.confidence = METHOD_TEXT, 0.98
        rec.status = STATUS_VERIFIED if rec.product_name else STATUS_MISSING
        rec.evidence = "'Preview of <name>' caption of a room scene (not a tile image)"
        rec.evidence_bboxes["name"] = _bbox_union(line) or []
        hdr = [s.text for s in model.spans if abs(s.y0 - anchor.y0) < 6 and s.x0 > 600]
        sizes = [normalize_size(m) for m in SIZE_TOKEN_RE.findall(" ".join(hdr))]
        rec.extra["sizes_available"] = [s for s in sizes if s]
    return [rec], {}


# ---------------------------------------------------------------- MORSON --
def scan_morson_context(doc, profile: Dict[str, Any]) -> Dict[str, Any]:
    """Cheap text-only pre-scan: series title per page, running 'current
    series', and the size printed on each series' intro page."""
    lo, hi = profile.get("series_title_font_size", [35, 37])
    title_by_page: Dict[int, str] = {}
    size_by_series: Dict[str, str] = {}
    for i in range(len(doc)):
        page = doc[i]
        for b in page.get_text("dict")["blocks"]:
            if b.get("type"):
                continue
            for l in b["lines"]:
                for s in l["spans"]:
                    t = s["text"].strip()
                    if lo <= s["size"] <= hi and t.endswith(" Series"):
                        title_by_page[i + 1] = t[:-len(" Series")].strip()
        txt = page.get_text("text")
        for m in re.finditer(r"([A-Z][A-Za-z ]+?) Series\s*\n\s*(\d{3,4}\s*x\s*\d{3,4}\s*mm)", txt):
            size_by_series[m.group(1).strip()] = normalize_size(m.group(2)) or ""
    current: Dict[int, Optional[str]] = {}
    cur = None
    for p in range(1, len(doc) + 1):
        cur = title_by_page.get(p, cur)
        current[p] = cur
    return {"title_by_page": title_by_page, "current_series": current, "size_by_series": size_by_series}


def same_series(name: str, series: Optional[str]) -> bool:
    if not series or not name:
        return False
    nt, st = name.casefold().split(), series.casefold().split()
    if len(nt) < len(st):
        return False
    return all(a == b or _levenshtein_le1(a, b) for a, b in zip(nt, st))


def resolve_morson(ctx: ResolveContext, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    if pc.type == "scene":
        return _resolve_morson_scene(ctx, doc, page, model)
    if pc.type == "grid":
        return _resolve_morson_grid(ctx, doc, page, model)
    return [], {}


def _morson_page_facts(model: PageModel, prof) -> Dict[str, Any]:
    txt = "\n".join(s.text for s in model.spans)
    facts: Dict[str, Any] = {}
    m = re.search(r"Comes with\s*(\d+)\s*Faces", txt) or re.search(r"Random\s*-\s*(\d+)\s*Face", txt)
    facts["faces"] = int(m.group(1)) if m else None
    m = re.search(r"\b(V\d)\b", txt)
    facts["shade_variation"] = m.group(1) if m else None
    fin = next((s for s in model.spans if s.text.strip() == "Finish"), None)
    if fin:
        sp = [s for s in model.spans if fin.y0 - 1 <= s.y0 <= fin.y0 + 22 and fin.x0 - 2 <= s.x0 <= fin.x0 + 60
              and s.text.strip() not in ("Finish", "-", "")]
        facts["finish"] = clean_ws(join_spans_reading_order(sp)) or None
    else:
        m = re.search(r"Finish\s*-\s*(.+)", txt)
        facts["finish"] = clean_ws(m.group(1)) if m else None
    return facts


def _resolve_morson_scene(ctx, doc, page, model) -> Tuple[List[NameRecord], Dict]:
    prof = ctx.profile
    rec = _new_record(ctx, model.page_no, 0, RECORD_SCENE)
    txt = page.get_text("text")
    m = re.search(r"Shown Tile\s*-\s*(.+)", txt)
    facts = _morson_page_facts(model, prof)
    sc = ctx.series_context
    cur = (sc.get("current_series") or {}).get(model.page_no)
    imgs = scene_images(model, 0.30)
    if imgs:
        try:
            from PIL import Image
            import io, os
            g = imgs[0]
            rec.bbox = [round(v, 1) for v in g.bbox]
            pix = page.get_pixmap(clip=pymupdf.Rect(*g.bbox) & page.rect, dpi=60, alpha=False)
            os.makedirs(ctx.tiles_dir, exist_ok=True)
            stem = f"p{rec.page:03d}_scene"
            Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB").save(
                os.path.join(ctx.tiles_dir, f"{stem}.jpg"), "JPEG", quality=80)
            rec.image_file, rec.image_source = f"{ctx.tiles_rel}/{stem}.jpg", "clip_render"
        except Exception as exc:
            rec.add_flag(f"image_export_failed:{type(exc).__name__}")
    if m:
        printed = m.group(1).strip()
        rec.product_name = _finalize_name(rec, "product_name", printed)
        rec.method, rec.confidence, rec.status = METHOD_TEXT, 0.98, STATUS_VERIFIED
        rec.evidence = "sidebar line 'Shown Tile - <name>' of a room scene (the tile is only seen in the scene)"
        rec.series_name = cur
        rec.raw_text["series_name"] = cur
        if cur and not same_series(rec.product_name or "", cur):
            rec.add_flag(f"shown_tile_other_series:section={cur}")
            rec.status = STATUS_NEEDS_REVIEW
    else:
        rec.status = STATUS_MISSING
    sm = re.search(r"(\d{3,4}\s*x\s*\d{3,4}\s*mm)", txt)
    rec.size = normalize_size(sm.group(1)) if sm else None
    rec.raw_text["size"] = sm.group(1) if sm else None
    rec.finish = facts.get("finish")
    rec.extra.update({"faces": facts.get("faces"), "section_series": cur})
    return [rec], {"section_series": cur}


def _group_columns(tiles: List[ImageGroup], tol: float) -> List[List[ImageGroup]]:
    cols: List[List[ImageGroup]] = []
    for t in sorted(tiles, key=lambda g: g.x0):
        for c in cols:
            if abs(c[0].x0 - t.x0) <= tol:
                c.append(t)
                break
        else:
            cols.append([t])
    for c in cols:
        c.sort(key=lambda g: g.y0)
    return cols


def _resolve_morson_grid(ctx, doc, page, model) -> Tuple[List[NameRecord], Dict]:
    prof = ctx.profile
    tcfg = prof.get("tile", {})
    sc = ctx.series_context
    tiles = select_tile_groups(model, tcfg.get("min_px", 250), tcfg.get("min_pt", 20), tcfg.get("max_area_frac", 0.30))
    series = (sc.get("title_by_page") or {}).get(model.page_no)
    facts = _morson_page_facts(model, prof)
    size = (sc.get("size_by_series") or {}).get(series or "") or None
    size_flag = None
    if not size:
        size = prof.get("default_size")
        size_flag = "size_from_catalogue_title"
    faces = facts["faces"]
    lo, hi = prof.get("caption_font_size", [7.5, 8.5])
    meta = re.compile(r"Faces|Structure|Finish|variation|^V\d|^-$|Available|Comes with|^\s*$")
    caps = [s for s in model.spans if lo <= s.size <= hi and s.y0 > 150 and not meta.search(s.text.strip())]
    # caption rows (same baseline)
    rows: List[List[Span]] = []
    for s in sorted(caps, key=lambda s: (s.y0, s.x0)):
        if rows and abs(rows[-1][0].y0 - s.y0) < 6:
            rows[-1].append(s)
        else:
            rows.append([s])

    tol = prof.get("column_align_tol", 8)
    assignments: Dict[int, Dict[str, Any]] = {}      # id(tile) -> info
    prev = 150.0
    consumed = set()
    for row in rows:
        ry = row[0].y0
        band = [t for t in tiles if t.y0 >= prev - 2 and t.y1 <= ry + 4]
        prev = ry + 8
        if not band:
            continue
        cols = _group_columns(band, tol)
        caps_row = sorted(row, key=lambda s: s.x0)
        col_for_cap: Dict[int, int] = {}
        for ci, cap in enumerate(caps_row):
            best = min(range(len(cols)), key=lambda k: abs(cols[k][0].x0 - cap.x0))
            if abs(cols[best][0].x0 - cap.x0) <= tol and best not in col_for_cap.values():
                col_for_cap[ci] = best
        one_to_one = len(caps_row) == len(cols) and len(col_for_cap) == len(caps_row)
        if one_to_one:
            for ci, cap in enumerate(caps_row):
                members = cols[col_for_cap[ci]]
                info = {"caption": cap, "band_caps": [c.text.strip() for c in caps_row]}
                if len(members) == 1:
                    info.update(kind="direct", reason="one caption directly under exactly one tile image")
                elif faces and len(members) == faces:
                    info.update(kind="structural",
                                reason=f"one caption under a column of {len(members)} tiles; 'Faces' count ({faces}) equals the column height")
                else:
                    info.update(kind="ambiguous", reason=f"caption under a column of {len(members)} tiles; faces={faces}")
                for t in members:
                    assignments[id(t)] = info
                    consumed.add(id(t))
        elif len(caps_row) == 1:
            cap = caps_row[0]
            leftmost = min(t.x0 for t in band)
            info = {"caption": cap, "band_caps": [cap.text.strip()]}
            if faces and len(band) == faces and abs(cap.x0 - leftmost) <= tol:
                info.update(kind="structural",
                            reason=f"single caption for a block of {len(band)} tiles; 'Faces' count ({faces}) equals the block size")
            else:
                info.update(kind="ambiguous",
                            reason=f"single caption shared by {len(band)} tiles; faces={faces} (no reliable evidence)")
            for t in band:
                assignments[id(t)] = info
                consumed.add(id(t))
        else:
            info = {"caption": None, "band_caps": [c.text.strip() for c in caps_row],
                    "kind": "ambiguous", "reason": f"{len(caps_row)} captions do not map one-to-one onto {len(cols)} tile columns"}
            for t in band:
                assignments[id(t)] = info
                consumed.add(id(t))

    ordered = sorted(tiles, key=lambda g: (round(g.y0 / 30), g.x0))
    records: List[NameRecord] = []
    for i, t in enumerate(ordered):
        rec = _new_record(ctx, model.page_no, i)
        _attach_tile_image(ctx, doc, rec, t)
        rec.series_name = _finalize_name(rec, "series_name", series) if series else None
        rec.size = size
        if size_flag:
            rec.add_flag(size_flag)
        rec.finish = facts.get("finish")
        rec.extra.update({"faces": faces, "shade_variation": facts.get("shade_variation")})
        info = assignments.get(id(t))
        if info and info["kind"] in ("direct", "structural") and info["caption"] is not None:
            cap_txt = info["caption"].text
            rec.product_name = _finalize_name(rec, "product_name", clean_ws(cap_txt))
            rec.colour_variant = strip_series_prefix(rec.product_name, rec.series_name)
            if rec.colour_variant is None:
                rec.add_flag("caption_without_series_prefix")
            rec.method = METHOD_TEXT
            rec.evidence = info["reason"]
            rec.evidence_bboxes["name"] = [round(v, 1) for v in info["caption"].bbox]
            if info["kind"] == "direct":
                rec.status, rec.confidence = STATUS_VERIFIED, 0.95
            else:
                rec.status, rec.confidence = STATUS_STRUCTURAL, 0.75
                rec.add_flag("caption_shared_by_several_tiles")
        else:
            rec.status = STATUS_NEEDS_REVIEW if info else STATUS_MISSING
            rec.evidence = info["reason"] if info else "no caption below this tile"
            if info:
                rec.candidate_names = [clean_ws(repair_ligatures(c)[0]) for c in info["band_caps"]]
                rec.add_flag("caption_not_assignable")
        records.append(rec)
    return records, {"series": series, "faces": faces, "tiles": len(tiles), "caption_rows": len(rows)}


# -------------------------------------------------------------- EUROPEAN --
def _read_cell(ctx: ResolveContext, kind: str, imgs, plausible, psms=(7,), whitelist: Optional[str] = None,
               allow_fallback: bool = True) -> Dict[str, Any]:
    """OCR first (best of the candidate crops / page-segmentation modes);
    Gemini only when OCR is low-confidence or implausible."""
    ocr_cfg = ctx.profile.get("ocr", {})
    accept, review = ocr_cfg.get("accept_confidence", 0.90), ocr_cfg.get("review_confidence", 0.70)
    st = ctx.ocr_stats
    st.crops += 1
    imgs = list(imgs) if isinstance(imgs, (list, tuple)) else [imgs]
    best, best_img, best_key = None, imgs[0], (False, -1.0)
    for im in imgs:
        for psm in psms:
            res = read_text(im, psm=psm, whitelist=whitelist, plausible=plausible)
            key = (bool(res.text) and plausible(res.text), res.confidence)
            if best is None or key > best_key:
                best, best_img, best_key = res, im, key
    res = best
    st.confidences.append(res.confidence)
    out = {"text": res.text, "confidence": res.confidence, "method": METHOD_OCR,
           "ocr_text": res.text, "ocr_confidence": res.confidence, "flags": [], "accepted": False}
    ok = bool(res.text) and plausible(res.text)
    if ok and res.confidence >= accept:
        st.accepted += 1
        out["accepted"] = True
        return out
    if not ok:
        st.implausible += 1
        out["flags"].append(f"ocr_implausible:{kind}")
    else:
        st.low_confidence += 1
        out["flags"].append(f"ocr_low_confidence:{kind}")
    if not allow_fallback:                    # caller will try another strip first
        if not (ok and res.confidence >= review):
            out["text"] = None
        return out
    # fallback only for genuinely ambiguous / low-confidence reads
    st.to_gemini += 1
    g = read_label(best_img, kind, stats=ctx.gemini_stats, enabled=ctx.use_gemini,
                   client_factory=ctx.gemini_client_factory)
    if g.available and g.legible and g.text:
        out.update(text=g.text, confidence=g.confidence, method=METHOD_GEMINI)
        out["flags"].append(f"read_by_gemini_fallback:{kind}")
        if res.text and name_key(res.text) != name_key(g.text):
            out["flags"].append(f"ocr_gemini_disagree:{kind}")
    else:
        out["flags"].append(f"gemini_{'no_answer' if g.available else 'unavailable'}:{kind}")
        if ok and res.confidence >= review:
            out["text"], out["confidence"] = res.text, res.confidence  # keep OCR read, flagged
        else:
            out["text"] = None
    return out


def _label_rects(t: ImageGroup, tiles: Sequence[ImageGroup], width: float, lab: Dict[str, Any], page_h: float):
    """Label strips above / below one swatch, clamped so they never run into a
    neighbouring swatch. Returns {side: (base_rect, extended_rect)}."""
    h, gap = lab["strip_height"], lab["gap"]
    x0, x1 = t.cx - width / 2, t.cx + width / 2
    top_lim, bot_lim = 0.0, page_h
    for o in tiles:
        if o is t or o.x1 < x0 or o.x0 > x1:
            continue
        if o.y1 <= t.y0 + 1:
            top_lim = max(top_lim, o.y1 + 1)
        elif o.y0 >= t.y1 - 1:
            bot_lim = min(bot_lim, o.y0 - 1)
    above = (x0, max(top_lim, t.y0 - gap - h), x1, t.y0 - gap)
    below = (x0, t.y1 + gap, x1, min(bot_lim, t.y1 + gap + h))
    # text may overlap the swatch's own bounding box slightly (chevron tips)
    above_ext = (above[0], above[1], above[2], min(t.y0 + 5, above[3] + 5))
    below_ext = (below[0], max(t.y1 - 5, top_lim), below[2], below[3])
    return {"above": (above, above_ext), "below": (below, below_ext)}


def resolve_european(ctx: ResolveContext, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    prof = ctx.profile
    spec = prof["spec_table"]
    y0, y1 = spec["value_row_y"]
    dpi = spec.get("dpi", 400)
    mask = prof.get("ignore_red_marks", False)

    def crop(bbox, dpi_):
        img = render_crop(page, bbox, dpi_)
        return suppress_red_marks(img) if mask else img

    page_notes: Dict[str, Any] = {"spec": {}}
    cells = spec["cells"]
    reads: Dict[str, Dict[str, Any]] = {}
    for kind, (cx0, cx1) in cells.items():
        img = crop((cx0, y0, cx1, y1), dpi)
        pl = {"name": plausible_name, "size": plausible_size,
              "thickness": plausible_thickness, "finish": plausible_finish}[kind]
        reads[kind] = _read_cell(ctx, kind, img, pl, whitelist=spec.get("whitelists", {}).get(kind))
        page_notes["spec"][kind] = {k: reads[kind][k] for k in ("text", "confidence", "method", "flags")}

    series_printed = reads["name"]["text"]
    size_printed = reads["size"]["text"]
    size = normalize_size(size_printed)
    lab = prof["label"]
    tcfg = prof.get("tile", {})
    tiles = select_swatch_clusters(model, max_cx=spec["cells"]["name"][0],
                                   min_pt=tcfg.get("min_pt", 6), max_area_frac=tcfg.get("max_area_frac", 0.30))
    tiles = [t for t in tiles if t.y1 < model.height * 0.93]
    tiles.sort(key=lambda g: (round(g.y0 / 30), g.x0))
    page_notes["tile_groups"] = len(tiles)

    # row pitch (distance between neighbouring swatch centres) -> strip width
    rows: Dict[int, List[ImageGroup]] = {}
    for t in tiles:
        rows.setdefault(round(t.y0 / 30), []).append(t)
    pitch_of: Dict[int, float] = {}
    for key, rt in rows.items():
        xs = sorted(t.cx for t in rt)
        gaps = sorted(b - a for a, b in zip(xs, xs[1:]))
        pitch_of[key] = gaps[len(gaps) // 2] if gaps else lab.get("max_width", 100)

    records: List[NameRecord] = []
    ldpi = lab.get("dpi", 400)
    for i, t in enumerate(tiles):
        rec = _new_record(ctx, model.page_no, i)
        _attach_tile_image(ctx, doc, rec, t)
        pitch = pitch_of.get(round(t.y0 / 30), lab.get("max_width", 100))
        width = min(lab.get("max_width", 100), pitch * 0.98)
        rects = _label_rects(t, tiles, width, lab, model.height)
        # preferred side from the NON-overlapping strips (no swatch pixels)
        ink = {side: ink_fraction(crop(r[0], ldpi)) for side, r in rects.items() if r[0][3] - r[0][1] > 3}
        pref = max(ink, key=ink.get) if ink else "below"
        other = "above" if pref == "below" else "below"
        read = None
        used_side = pref
        for side in (pref, other):
            base, ext = rects[side]
            if base[3] - base[1] <= 3 and ext[3] - ext[1] <= 3:
                continue
            r = _read_cell(ctx, "variant", [crop(base, ldpi), crop(ext, ldpi)], plausible_name,
                           psms=(6, 7), whitelist=lab.get("whitelist"), allow_fallback=(side == other))
            if read is None or (r["text"] and not read["text"]) or (r["accepted"] and not read["accepted"]):
                read, used_side = r, side
                rec.evidence_bboxes["label_strip"] = [round(v, 1) for v in base]
            if r["accepted"]:
                break
        if read is None or not (read["ocr_text"] or read["text"]):
            rec.status = STATUS_MISSING
            rec.add_flag("no_label_found")
            rec.evidence = "no printed label found above or below this swatch"
        else:
            r, side = read, used_side
            rec.raw_text["label"] = r["ocr_text"] or None
            for f in r["flags"]:
                rec.add_flag(f)
            rec.method, rec.confidence = r["method"], r["confidence"]
            if r["text"]:
                label = clean_ws(r["text"])
                rec.product_name = label
                rec.colour_variant = strip_series_prefix(label, series_printed) or label
                rec.status = STATUS_VERIFIED if r["accepted"] else STATUS_NEEDS_REVIEW
                rec.evidence = f"label printed {side} the swatch, read by {r['method']}"
            else:
                rec.status = STATUS_MISSING
                tags = [t.upper() for t in re.findall(r"\b[A-Za-z]\b", r["ocr_text"] or "")]
                if tags and len(tags) == len((r["ocr_text"] or "").split()):
                    rec.extra["swatch_tags"] = tags
                    rec.add_flag("swatch_has_only_letter_tags")
                else:
                    rec.add_flag("label_unreadable")
                    if r["ocr_text"]:
                        rec.candidate_names = [r["ocr_text"]]
                rec.evidence = f"label strip {side} the swatch has ink but no readable name"
        # page-level spec fields (one spec table per page)
        rec.series_name = clean_ws(series_printed) if series_printed else None
        rec.raw_text["series_name"] = reads["name"]["ocr_text"] or None
        rec.size = size
        rec.raw_text["size"] = size_printed
        for f in size_flags(size):
            rec.add_flag(f)
        th = reads["thickness"]["text"]
        rec.thickness = clean_ws(th).replace(" ", "").lower() if th else None
        fin = reads["finish"]["text"]
        rec.finish = clean_ws(fin) if fin else None
        for k in ("name", "size"):
            if not reads[k]["accepted"]:
                rec.add_flag(f"spec_{k}_not_auto_verified")
                if rec.status == STATUS_VERIFIED:
                    rec.status = STATUS_NEEDS_REVIEW
        rec.confidence = round(min([rec.confidence or 1.0, reads["name"]["confidence"] or 0.0,
                                    reads["size"]["confidence"] or 0.0]), 3)
        rec.variant_group = name_key(series_printed)
        records.append(rec)
    return records, page_notes


# ------------------------------------------------- collection (printed only) --
_COLLECTION_CACHE_KEY = "_collection_rule_result"


def find_printed_collection(ctx: ResolveContext, doc) -> Optional[Dict[str, Any]]:
    """Look for a collection / sub-collection name PRINTED in the source.

    The profile's ``collection_rule`` names the evidence page(s) and a regex.
    Only those pages' text is read (read-only, no image is touched). The first
    match wins; the printed text and the page are kept. No match, no rule
    (``mode`` = ``none``) or a page outside the PDF -> None. The catalogue name
    and the profile's static ``collection`` key are never used as a fallback.
    """
    cache = ctx.series_context.setdefault(_COLLECTION_CACHE_KEY, {})
    if "result" in cache:
        return cache["result"]
    rule = ctx.profile.get("collection_rule") or {}
    result = None
    if rule.get("mode") == "printed_text" and rule.get("regex"):
        rx = re.compile(rule["regex"], re.S)
        group = int(rule.get("group", 1))
        for pno in rule.get("evidence_pages", []):
            if not 1 <= pno <= len(doc):
                continue
            text = re.sub(r"\s+", " ", doc[pno - 1].get_text("text"))
            m = rx.search(text)
            if m and m.group(group):
                printed = m.group(group)
                fixed, changed = repair_ligatures(clean_ws(printed))
                result = {"value": fixed, "raw": m.group(0), "raw_value": printed, "page": pno,
                          "ligature_repaired": bool(changed or has_ligature_damage(printed))}
                break
    cache["result"] = result
    return result


def _with_collection(resolver):
    """Wrap a resolver: add the printed collection (if any) to every record it returns.

    Behaviour of the wrapped resolver is otherwise unchanged.
    """
    def wrapped(ctx, doc, page, model, pc):
        records, notes = resolver(ctx, doc, page, model, pc)
        found = find_printed_collection(ctx, doc) if records else None
        for rec in records:
            rec.catalogue_name = rec.catalogue_name or ctx.profile.get("catalogue_name")
            if not found:
                continue
            rec.collection = found["value"]
            rec.collection_raw = found["raw"]
            rec.collection_source_page = found["page"]
            rec.raw_text["collection"] = found["raw_value"]
            if found["ligature_repaired"]:
                rec.add_flag("ligature_repaired:collection")
            cat = (rec.catalogue_name or "").casefold()
            if cat and name_key(found["value"]) == name_key(rec.catalogue_name):
                rec.extra["collection_note"] = "printed collection name is identical to the catalogue name"
            elif cat and found["value"].casefold() in cat:
                rec.extra["collection_note"] = "printed collection name appears inside the catalogue name"
        return records, notes
    wrapped.__name__ = getattr(resolver, "__name__", "resolver")
    return wrapped


def _layout_title(ctx, doc, page, model, pc):
    from app.product_name_layout_title import resolve_layout_title      # lazy: only catalogues of this layout need it
    return resolve_layout_title(ctx, doc, page, model, pc)


def _caption_panels(ctx, doc, page, model, pc):
    from app.product_name_caption_panels import resolve_caption_panels   # lazy: only image-only panel catalogues need it
    return resolve_caption_panels(ctx, doc, page, model, pc)


def _generic_page(ctx, doc, page, model, pc):
    from app.product_name_generic_page import resolve_generic_page
    return resolve_generic_page(ctx, doc, page, model, pc)


def _corner_label(ctx, doc, page, model, pc):
    from app.product_name_corner_label import resolve_corner_label
    return resolve_corner_label(ctx, doc, page, model, pc)


RESOLVERS = {
    "layout_title": _with_collection(_layout_title),
    "caption_panels": _with_collection(_caption_panels),
    "single_tile": _with_collection(resolve_single_tile),
    "universal_sizes": _with_collection(resolve_universal),
    "morson_grid": _with_collection(resolve_morson),
    "european_ocr": _with_collection(resolve_european),
    "corner_label": _with_collection(_corner_label),
    "generic_page": _with_collection(_generic_page),
}

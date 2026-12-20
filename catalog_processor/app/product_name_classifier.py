"""Page classification driven by a per-catalogue profile.

A profile (``config/name_profiles/*.json``) lists ordered ``page_types``
rules; the first rule whose ``when`` predicates all hold wins. Unmatched
pages are ``other`` and produce no tile records (they are still listed in
the page report so nothing is silently dropped).

Supported predicates (all optional, ANDed):
  span_size          [lo, hi]   at least one span with font size in range
  span_size_text     regex      ... and that span's text matches
  text_regex         regex      page text matches
  not_text_regex     regex      page text must NOT match
  tile_images_min/max int       number of tile-like images (profile ``tile``)
  no_text            true       page has no embedded text layer
  spec_table         true       vector spec-table template is present
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pymupdf

from app.product_name_layout import PageModel, select_tile_groups

PROFILE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "config", "name_profiles")


@dataclass
class PageClass:
    page: int
    type: str
    reasons: List[str] = field(default_factory=list)
    tile_images: int = 0


def load_profile(name_or_path: str) -> Dict[str, Any]:
    path = name_or_path
    if not os.path.isfile(path):
        path = os.path.join(PROFILE_DIR, f"{name_or_path}.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def detect_spec_table(page: "pymupdf.Page", cfg: Dict[str, Any]) -> bool:
    """True when the fixed European spec-table template (vertical column
    separators) is drawn on the page. The template is vector art, so this
    works on pages that have no text layer at all."""
    xs = cfg.get("column_separators_x") or []
    y0, y1 = cfg.get("separator_y_range", [440, 490])
    tol = cfg.get("separator_tol", 2.0)
    found = set()
    for d in page.get_drawings():
        r = d["rect"]
        if r.width < 2.5 and r.height > 8 and y0 <= r.y0 <= y1:
            for i, x in enumerate(xs):
                if abs(r.x0 - x) <= tol:
                    found.add(i)
    return len(found) >= max(3, len(xs) - 2)


def classify_page(page: "pymupdf.Page", model: PageModel, profile: Dict[str, Any]) -> PageClass:
    tile_cfg = profile.get("tile", {})
    tiles = select_tile_groups(
        model,
        min_px=tile_cfg.get("min_px", 250),
        min_pt=tile_cfg.get("min_pt", 20.0),
        max_area_frac=tile_cfg.get("max_area_frac", 0.30),
        merge_same_xref=tile_cfg.get("merge_same_xref", False),
    )
    text = model.text()
    for rule in profile.get("page_types", []):
        when = rule.get("when", {})
        why: List[str] = []
        ok = True
        if "span_size" in when:
            lo, hi = when["span_size"]
            rx = re.compile(when["span_size_text"]) if "span_size_text" in when else None
            hit = [s for s in model.spans if lo <= s.size <= hi and (rx is None or rx.search(s.text.strip()))]
            ok &= bool(hit)
            why.append(f"span_size{when['span_size']}={len(hit)}")
        if ok and "text_regex" in when:
            m = bool(re.search(when["text_regex"], text, re.S))
            ok &= m
            why.append(f"text_regex={m}")
        if ok and "not_text_regex" in when:
            m = not re.search(when["not_text_regex"], text, re.S)
            ok &= m
            why.append(f"not_text_regex={m}")
        if ok and "tile_images_min" in when:
            ok &= len(tiles) >= when["tile_images_min"]
            why.append(f"tiles>={when['tile_images_min']}({len(tiles)})")
        if ok and "tile_images_max" in when:
            ok &= len(tiles) <= when["tile_images_max"]
            why.append(f"tiles<={when['tile_images_max']}({len(tiles)})")
        if ok and when.get("no_text"):
            ok &= not model.has_text
            why.append(f"no_text={not model.has_text}")
        if ok and when.get("spec_table"):
            st = detect_spec_table(page, profile.get("spec_table", {}))
            ok &= st
            why.append(f"spec_table={st}")
        if ok:
            return PageClass(page=model.page_no, type=rule["type"], reasons=why, tile_images=len(tiles))
    return PageClass(page=model.page_no, type="other", reasons=["no rule matched"], tile_images=len(tiles))

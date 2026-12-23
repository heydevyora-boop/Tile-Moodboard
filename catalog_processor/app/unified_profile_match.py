"""Catalogue-profile matching: filename AND the PDF's own text, never the filename alone.

A profile (config/name_profiles/*.json) says which files it may describe (``pdf_name_patterns``) and, optionally, what the PDF
itself must say (``text_signatures``: {"all": [...], "any": [...]} -- lower-case substrings tested against the PDF's text with
all whitespace removed, so "C O L L E C T I O N" and "Collection" both match).

* a profile WITH signatures matches when the signatures hold -- even if the file was renamed -- and only if the brand/family
  text is really in the PDF; a filename that merely looks right is rejected with a reason.
* a profile WITHOUT signatures (an image-only catalogue, e.g. the European OCR one) can only match by filename; the evidence says so.
* a name that is not a readable PDF (unit tests, a half-copied file) falls back to the filename check and says so.
* when two profiles match, nothing is selected (ambiguous) instead of guessing.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

TEXT_PAGES_FIRST = 12          # pages read from the front; the last page (legal/footer line) is read too


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def normalize_name(name: str) -> List[str]:
    stem = os.path.basename(str(name))
    return [stem, re.sub(r"[\s\-]+", "_", stem), re.sub(r"[\s_\-]+", "", stem).lower()]


def load_profiles(profile_dir: str) -> List[Dict[str, Any]]:
    out = []
    if os.path.isdir(profile_dir):
        for fn in sorted(os.listdir(profile_dir)):
            if fn.endswith(".json"):
                with open(os.path.join(profile_dir, fn), encoding="utf-8") as fh:
                    out.append(json.load(fh))
    return out


def pdf_text_sample(pdf_path: str) -> Optional[Dict[str, Any]]:
    """Squashed text of the first pages + the last page, and the page count; None when the file is not a readable PDF."""
    if not os.path.isfile(str(pdf_path)):
        return None
    try:
        import pymupdf
        with pymupdf.open(str(pdf_path)) as doc:
            n = len(doc)
            if n == 0:
                return None
            idx = list(range(min(TEXT_PAGES_FIRST, n))) + ([n - 1] if n > TEXT_PAGES_FIRST else [])
            return {"pages": n, "text": _squash(" ".join(doc[i].get_text() for i in idx))}
    except Exception:  # noqa: BLE001 -- not a PDF we can read
        return None


def _signature_result(sig: Dict[str, Any], text: str) -> Dict[str, Any]:
    allk = [s.lower() for s in sig.get("all", [])]
    anyk = [s.lower() for s in sig.get("any", [])]
    missing = [s for s in allk if s not in text]
    anyhit = [s for s in anyk if s in text]
    ok = not missing and (not anyk or bool(anyhit))
    return {"ok": ok, "missing": missing, "found": [s for s in allk if s in text] + anyhit,
            "any_needed": anyk if anyk and not anyhit else []}


def match_profile(pdf: str, profile_dir: Optional[str] = None) -> Dict[str, Any]:
    """-> {"profile": dict|None, "evidence": [str], "reason": str|None, "pages": int|None, "basis": ...}."""
    if profile_dir is None:
        from app.unified_usb_hook import PROFILE_DIR
        profile_dir = PROFILE_DIR
    names = normalize_name(pdf)
    profiles = load_profiles(profile_dir)
    sample = pdf_text_sample(pdf)
    res: Dict[str, Any] = {"profile": None, "evidence": [], "reason": None, "pages": sample["pages"] if sample else None,
                           "basis": None}
    hits: List[Dict[str, Any]] = []
    near: List[str] = []
    for prof in profiles:
        pid = prof.get("catalog_id")
        by_name = any(re.search(p, c, re.I) for p in prof.get("pdf_name_patterns", []) for c in names[:2])
        sig = prof.get("text_signatures")
        if sample is None:                                   # unreadable PDF / only a name: filename is all there is
            if by_name:
                hits.append({"profile": prof, "evidence": [f"file name matches {pid} (PDF text not readable: filename only)"],
                             "basis": "filename_only"})
            continue
        if sig and not (sample["text"] or "").strip():       # a scanned, text-less catalogue: nothing to check a
            if by_name:                                       # signature against, so the file name is all there is
                hits.append({"profile": prof, "evidence": [f"file name matches {pid}; this PDF has no text layer at all, "
                                                           "so the profile's text signature could not be checked"],
                             "basis": "filename_only"})
            continue
        if sig:
            r = _signature_result(sig, sample["text"])
            if r["ok"]:
                ev = [f"PDF text contains {', '.join(repr(x) for x in r['found'])}"]
                ev.append("file name also matches" if by_name else "file name does not match (matched on PDF text alone)")
                hits.append({"profile": prof, "evidence": ev, "basis": "text+filename" if by_name else "text"})
            elif by_name:
                near.append(f"file name looks like {pid} but the PDF text lacks {r['missing'] or r['any_needed']}: not assigned")
        elif by_name:
            hits.append({"profile": prof, "evidence": [f"file name matches {pid}; this profile has no text signature "
                                                      "(image-only catalogue): filename is the only evidence"],
                         "basis": "filename_only"})
    if len(hits) == 1:
        res.update(profile=hits[0]["profile"], evidence=hits[0]["evidence"], basis=hits[0]["basis"])
    elif len(hits) > 1:
        res["reason"] = "ambiguous: " + ", ".join(h["profile"].get("catalog_id", "?") for h in hits) + " all match; none selected"
    else:
        res["reason"] = "; ".join(near) if near else (
            "no profile describes this catalogue (neither its file name nor its text matches a known family)"
            if sample else "no profile matches the file name (PDF text not readable)")
    return res


def fingerprint(pdf_path: str, max_pages: int = 12) -> Dict[str, Any]:
    """Structure facts used to decide which profile family an UNSUPPORTED catalogue belongs to (nothing is invented)."""
    import pymupdf
    fp: Dict[str, Any] = {"file": os.path.basename(pdf_path), "size_mb": round(os.path.getsize(pdf_path) / 1e6, 1)}
    with pymupdf.open(pdf_path) as doc:
        n = len(doc)
        fp["pages"] = n
        texts, imgs, titles = [], 0, []
        sizes: Dict[str, int] = {}
        for i in range(n):
            pg = doc[i]
            t = pg.get_text()
            texts.append(t)
            imgs += len(pg.get_image_info())
            for m in re.findall(r"\b(\d{2,4})\s*[xX×]\s*(\d{2,4})(?:\s*mm)?\b", t):
                k = f"{m[0]}x{m[1]}"
                sizes[k] = sizes.get(k, 0) + 1
        for i in range(min(max_pages, n)):
            try:
                spans = [(s["size"], s["text"].strip()) for b in doc[i].get_text("dict")["blocks"] if b.get("type") == 0
                         for ln in b["lines"] for s in ln["spans"] if s["text"].strip()]
                if spans:
                    big = max(s for s, _t in spans)
                    titles.append((i + 1, " ".join(t for s, t in spans if s >= big - 0.5)[:60]))
            except Exception:  # noqa: BLE001
                pass
        full = _squash(" ".join(texts))
        words = {"seron": "seron" in full, "granito": "granito" in full, "carving": "carving" in full,
                 "thickness_mm": bool(re.search(r"\b\d{1,2}\s*mm\b", " ".join(texts), re.I))}
        fp.update(images_total=imgs, text_chars=sum(len(t) for t in texts), text_less_pages=sum(1 for t in texts if len(t.strip()) < 15),
                  sizes_printed=dict(sorted(sizes.items(), key=lambda kv: -kv[1])[:6]), page_titles=titles[:6],
                  finish_words=sorted({w for w in ("glossy", "matt", "matte", "satin", "rustic", "carving", "high glossy", "lappato",
                                                   "polished", "structure", "pearl", "marble", "wooden", "r10", "r11")
                                       if w.replace(" ", "") in full}),
                  signals=words, preview_pages=sum(1 for t in texts if re.search(r"preview\s+of", t, re.I)))
    return fp

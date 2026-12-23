"""Publish ONE tile's metadata to UNIFIED_PRODUCT_MASTER the moment the existing extractor has uploaded it.

The extractor's own per-tile upload callback (DRIVE_UPLOAD_LISTENER) hands us the tile and its Drive result. For that tile we:
read the page's printed names with the Unified Metadata Engine (once per page, cached), associate by geometry, generate the SKU,
and upsert exactly that row (idempotent by Unified ID). Nothing else is written; no legacy MASTER row; no image logic here.

Anything that fails for a tile is logged and left for the per-catalogue backfill stage that runs when the PDF finishes.
"""
from __future__ import annotations

import csv
import hashlib
import os
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from app.console_utf8 import say


class TileStreamer:
    def __init__(self, hook: Any, collector: Any, env: Dict[str, str], dry: bool, stage_kwargs: Dict[str, Any],
                 run_dir: str, existing_skus: Dict[str, Any], name_runner: Optional[Callable] = None) -> None:
        self.hook, self.collector, self.env, self.dry = hook, collector, env, dry
        self.kw = dict(stage_kwargs)
        self.run_dir, self.existing_skus, self.name_runner = run_dir, existing_skus, name_runner
        self.pdf: Optional[str] = None
        self.blocked = ""
        self.profile: Optional[Dict[str, Any]] = None
        self.pages: Dict[int, List[Dict[str, Any]]] = {}
        self.done: Set[Tuple[int, int]] = set()
        self.failed = 0
        self.held = 0
        self.sources_seen: Set[str] = set()               # command-line route: source images already published from
        self.multi: Set[str] = set()                      # ... and those a second product was cut from (left to the PDF-end stage)
        self.outcomes: List[Dict[str, Any]] = []          # one entry per approved image that reached Drive (for the reconciliation)
        self._said_no_names = False
        self._said_extractor_name = False
        self._said_gap = False            # the "your rows are landing in a gap" note is worth saying once per run
        self._svc: Any = None
        factory = self.kw.get("service_factory")
        if factory is not None:                       # one Sheets service for the whole run, not one per tile
            def cached() -> Any:
                if self._svc is None:
                    self._svc = factory()
                return self._svc
            self.kw["service_factory"] = cached

    def begin(self, pdf_path: Any) -> None:
        self.pdf = str(pdf_path)
        self.profile = self.hook.select_profile(str(self.pdf))
        self.pages, self.done, self.failed, self.held = {}, set(), 0, 0
        self.sources_seen, self.multi = set(), set()
        self.outcomes = []
        self.blocked = ""
        self._said_no_names = False
        self._said_extractor_name = False
        if self.profile is None:
            # No profile describes this catalogue, so the engine cannot read its printed text. The extractor has just read a
            # product name off the same page: publish with THAT, marked as the extractor's reading (see unified_extractor_names).
            self.profile = {"catalog_id": os.path.splitext(os.path.basename(self.pdf))[0].strip().lower(), "no_profile": True}
            say(f"[unified-metadata] {os.path.basename(self.pdf)}: no catalogue profile; rows are published with the name the "
                f"image extractor read from the page (marked needs_review), so no product is lost")
            return
        # same safety guard as a whole-PDF run: a PDF over the profile's page cap needs UNIFIED_METADATA_ALLOW_FULL=true
        cap = self.profile.get("max_pages_without_approval")
        allow_full = str(self.env.get(self.hook.ENV_ALLOW_FULL, "")).strip().lower() in self.hook._TRUE
        if cap and not allow_full:
            try:
                import pymupdf
                with pymupdf.open(self.pdf) as doc:
                    total = len(doc)
                if total > cap:
                    self.blocked = (f"{os.path.basename(self.pdf)} has {total} pages but the approved scope is {cap}; "
                                    f"set UNIFIED_METADATA_ALLOW_FULL=true in .env to read names from every page")
                    say(f"[unified-metadata] NOTE: {self.blocked}")
            except Exception:  # noqa: BLE001 -- unknown page count: do not block
                pass

    def _catalogue_brand(self) -> Optional[str]:
        """The brand the pipeline resolved for this catalogue -- the Drive brand folder its images go into.

        It is the brand the run prints as 'Brand : ...', so the sheet's Brand column says the same as Drive.
        """
        fn = self.kw.get("brand_fn")
        if not fn:
            return None
        try:
            return fn(self.pdf)
        except Exception:  # noqa: BLE001 -- a brand we cannot resolve is left empty, never guessed
            return None

    def _page_reader_allowed(self) -> bool:
        """Gemini reads a WHOLE page only for a catalogue with no profile of its own, and only one with no text layer.

        A profiled catalogue reads its own regions and never needs this; a page that carries text is read from the
        text. UNIFIED_GENERIC_READER=false switches the generic reader off altogether.
        """
        return bool((self.profile or {}).get("generic")) and self.hook.generic_reader_allowed(self.env)

    def _names_for_page(self, page: int) -> List[Dict[str, Any]]:
        if page in self.pages:
            return self.pages[page]
        if self.profile and self.profile.get("no_profile"):      # nothing describes this catalogue: no engine reading exists
            self.pages[page] = []
            return []
        if self.blocked:
            self.pages[page] = []
            return []
        allow_full = str(self.env.get(self.hook.ENV_ALLOW_FULL, "")).strip().lower() in self.hook._TRUE
        recs: List[Dict[str, Any]] = []
        try:
            runner = self.name_runner
            if runner is None:
                from app.product_name_backfill import run_catalog as runner       # lazy: heavy imports only when used
            stem = os.path.splitext(os.path.basename(self.pdf))[0].strip()
            res = runner(self.pdf, self.profile, os.path.join(self.run_dir, stem, f"names_p{page:03d}"),
                         pages=[page], use_gemini=self._page_reader_allowed(), allow_full=allow_full)
            recs = [r.to_dict() for r in res["records"]]
        except Exception as exc:  # noqa: BLE001 -- reported; the tile is still published without invented names
            say(f"[unified-metadata]   page {page}: names not read ({type(exc).__name__}: {exc})")
        self.pages[page] = recs
        if recs and not any(r.get("product_name") for r in recs) and not self._said_no_names:
            self._said_no_names = True
            say(f"[unified-metadata] NOTE: no printed product name could be read on page {page} of "
                f"{os.path.basename(self.pdf)} ({self.name_reading_tools()}). A row is written only for a product whose name "
                f"is printed in the catalogue, so these images stay in Drive without a row until a name can be read.")
        return recs

    @staticmethod
    def name_reading_tools() -> str:
        """What is available on THIS machine to read a printed name: said once when nothing could be read."""
        from app.product_name_gemini_fallback import gemini_configured
        from app.product_name_ocr import tesseract_available
        return (f"tesseract OCR: {'installed' if tesseract_available() else 'NOT installed'}; "
                f"Gemini label reader: {'GEMINI_API_KEY configured' if gemini_configured() else 'no GEMINI_API_KEY'}")

    def printed_product_at(self, page: Any, image_path: Any) -> Optional[str]:
        """The product name the catalogue PRINTS at this picture's place on the page, or None.

        The image extractor asks this before it throws a picture away: a panel the catalogue itself labels with a product name is
        a product, whatever a picture classifier makes of it. Only a name the engine verified counts, and only when the printed
        name's box really covers this picture (the same geometry rule the join uses). Never raises into the extractor."""
        try:
            if self.pdf is None or self.profile is None or self.blocked:
                return None
            page = int(page)
            named = [r for r in self._names_for_page(page)
                     if r.get("product_name") and r.get("status") in ("verified", "structural")]
            if not named:
                return None
            from app.unified_join import validate_association
            path = str(image_path)
            if not os.path.isfile(path):
                return None
            img = self.hook.ExtractedImage(original_page=page, image_index=0, file=os.path.basename(path), sha256="",
                                           width=0, height=0, xref=None, bboxes=[])
            from app.unified_bbox_recovery import recover_missing_bboxes
            recover_missing_bboxes(self.pdf, [img], os.path.dirname(path))
            best, name = 0.0, None
            for r in named:
                ok, o = validate_association(img, r)
                if ok and o > best:
                    best, name = o, r["product_name"]
            return name
        except Exception as exc:  # noqa: BLE001 -- a diagnosis that fails must never change what the extractor does
            say(f"[unified-metadata] printed-name lookup failed ({type(exc).__name__}: {exc})")
            return None

    def tile(self, product_id: str, image: Dict[str, Any], uploaded: Dict[str, Any]) -> bool:
        if self.pdf is None or self.profile is None:
            return False
        h = self.hook
        try:
            page, idx = int(image["page"]), int(image["image_index"])
            path = image["path"]
            with open(path, "rb") as f:
                sha = hashlib.sha256(f.read()).hexdigest()
            bb = image.get("page_bbox")
            img = h.ExtractedImage(original_page=page, image_index=idx, file=image["filename"], sha256=sha,
                                   width=int(image.get("width") or 0), height=int(image.get("height") or 0), xref=None,
                                   bboxes=[tuple(float(v) for v in bb)] if bb else [])
            from app.unified_bbox_recovery import recover_missing_bboxes
            recover_missing_bboxes(self.pdf, [img], os.path.dirname(path))
            p = self.profile
            catalog_id = p.get("catalog_id") or os.path.splitext(os.path.basename(self.pdf))[0].lower()
            cat_name = p.get("catalogue_name") or h.catalogue_from_pdf_name(self.pdf)
            cat_src = (f"profile:{p.get('catalogue_name_source') or 'catalogue_name'}" if p.get("catalogue_name")
                       else "pdf_file_name")
            products, _jr = h.join([img], self._names_for_page(page), catalog_id=catalog_id,
                                   pdf_name=os.path.basename(self.pdf), catalogue_name=cat_name, catalogue_source=cat_src,
                                   profile_collection_hint=p.get("collection"))
            from app.unified_extractor_names import apply_extractor_names
            fill = apply_extractor_names(products, {(page, idx): image}, catalogue_text=cat_name,
                                         enabled=self.hook.extractor_names_allowed(self.env),
                                         # blocked by the page cap means the names were never READ, not that none is printed:
                                         # that tile waits for UNIFIED_METADATA_ALLOW_FULL instead of taking an empty row
                                         mark_unnamed=self.hook.rows_without_name_allowed(self.env) and not self.blocked,
                                         catalogue_brand=self._catalogue_brand())
            if fill["filled"] and not self._said_extractor_name:
                self._said_extractor_name = True
                say(f"[unified-metadata] {os.path.basename(self.pdf)}: Product Name taken from the image extractor's own "
                    f"reading of the page (Method 'extractor', Verification Status 'needs_review')")
            h.apply_skus_to_products(products, existing=self.existing_skus)
            from app.unified_sku_wiring import sku_identity
            for pr in products:
                if pr.product_code:
                    self.existing_skus[pr.product_code] = sku_identity(pr)
            brand_fn = self.kw.get("brand_fn")
            ids = {pr.unified_id: product_id for pr in products}
            rep = h.publish_unified(products, ids, collector=self.collector, env=self.env, dry_run=self.dry,
                                    spreadsheet_id=self.kw.get("spreadsheet_id") or self.env.get("GOOGLE_SHEET_ID"),
                                    service_factory=self.kw.get("service_factory"),
                                    backend_sync_fn=self.kw.get("backend_sync_fn"),
                                    brand_by_uid=({pr.unified_id: brand_fn(self.pdf) for pr in products} if brand_fn else {}))
            say(f"[unified-metadata] SHEET_PUBLISH_STARTED {os.path.basename(self.pdf)} p{page} ({product_id})")
            u = rep.get("unified_product_master") or {}
            wrote = int(u.get("inserted", 0)) + int(u.get("updated", 0)) + int(u.get("unchanged", 0))
            held = u.get("rejected") or []
            where = f"p{page} {os.path.basename(self.pdf)}"
            named = next((pr.product_name for pr in products if pr.product_name), None)
            overlap = None
            try:
                from app.unified_join import best_overlap
                overlap = round(max([best_overlap(img, r.get("bbox")) for r in self._names_for_page(page)] or [0.0]), 3)
            except Exception:  # noqa: BLE001 -- diagnostics only
                pass
            page_names = sorted({r.get("product_name") for r in self._names_for_page(page) if r.get("product_name")})
            out = {"page": page, "image_index": idx, "image_file": image["filename"], "product_id": product_id, "drive": True,
                   "product_name": named, "best_overlap": overlap, "page_names": page_names, "reasons": []}
            if wrote and not u.get("errors") and not u.get("error"):
                say(f"[unified-metadata] SHEET_PUBLISHED {where} ({product_id})")
                ver = u.get("verification")
                if ver is not None:                  # a live write: the row is read back before this tile counts as done
                    say(f"[unified-metadata] SHEET_READBACK_STARTED {where} ({product_id})")
                    bad = next((f for f in ver.get("failed", []) if f.get("product_id") == product_id), None)
                    if bad:
                        why = bad.get("reason", "")
                        if bad.get("fields"):
                            why += f" ({', '.join(bad['fields'][:6])})"
                        say(f"[unified-metadata] PUBLISH_VERIFICATION_FAILED {where} ({product_id}): {why}. "
                            f"The image stays in Drive and this row is published again, under the SAME Product ID, "
                            f"when the PDF ends.")
                        self.outcomes.append(dict(out, status="failed", reasons=[f"read-back: {why}"]))
                        return False                 # NOT marked done: the retry re-publishes this exact row
                    ok = next((f for f in ver.get("verified", []) if f.get("product_id") == product_id), None)
                    row_no = ok.get("row") if ok else None
                    say(f"[unified-metadata] PUBLISH_VERIFIED {where} ({product_id}) read back from "
                        f"{ver.get('tab')}" + (f" row {row_no}" if row_no else ""))
                    last = ver.get("last_row")
                    if row_no and last and last - row_no > 50 and not self._said_gap:
                        self._said_gap = True
                        say(f"[unified-metadata] NOTE: that row is {last - row_no} row(s) ABOVE the end of the tab "
                            f"(the tab reaches row {last}). Rows cleared by hand leave empty rows behind and new "
                            f"products land in that gap, so the end of the sheet looks empty. To put every row "
                            f"together: python run_folder.py --compact")
                self.outcomes.append(dict(out, status="written"))
                say(f"[unified-metadata] tile {where} -> UNIFIED_PRODUCT_MASTER written ({product_id})")
                self.done.add((page, idx))
                return True
            if held and not u.get("errors") and not u.get("error") and not wrote:
                why = "; ".join(sorted({r for x in held for r in x.get("reasons", [])}))[:200]
                self.outcomes.append(dict(out, status="held", reasons=sorted({r for x in held for r in x.get("reasons", [])})))
                say(f"[unified-metadata] tile {where} HELD BACK (not written, image stays in Drive): {why}")
                self.held += 1
                self.done.add((page, idx))          # a decided outcome: the end-of-PDF backfill would reach the same answer
                return False
            say(f"[unified-metadata] tile {where} NOT written ({rep.get('publish_status')}); retried when the PDF ends")
            self.outcomes.append(dict(out, status="failed", reasons=[f"publish status {rep.get('publish_status')}"]))
            self.failed += 1
            return False
        except Exception as exc:  # noqa: BLE001 -- never stops the extraction; the end-of-PDF backfill retries it
            self.outcomes.append({"page": locals().get("page"), "image_index": locals().get("idx"), "drive": True,
                                  "image_file": (image or {}).get("filename"), "product_id": product_id, "status": "failed",
                                  "reasons": [f"{type(exc).__name__}: {exc}"]})
            self.failed += 1
            say(f"[unified-metadata] tile publish failed ({type(exc).__name__}: {exc}); will be retried when the PDF ends")
            return False

    def reconcile_pdf(self) -> Optional[Dict[str, Any]]:
        """After a PDF: every approved Drive upload <-> a published row, every printed product <-> an approved image. Prints the
        result, writes reconciliation.json next to the run's names/, never raises and never writes to Google."""
        if self.pdf is None or self.profile is None:
            return None
        from app.unified_reconcile import format_report, reconcile, write_report
        records = None
        if not self.blocked and not (self.profile or {}).get("no_profile"):   # no profile: there is no engine reading to make
            try:                                            # ONE local text pass over the whole PDF (no Gemini, no Google)
                runner = self.name_runner
                if runner is None:
                    from app.product_name_backfill import run_catalog as runner
                stem = os.path.splitext(os.path.basename(self.pdf))[0].strip()
                allow_full = str(self.env.get(self.hook.ENV_ALLOW_FULL, "")).strip().lower() in self.hook._TRUE
                res = runner(self.pdf, self.profile, os.path.join(self.run_dir, stem, "names_all"), pages=None,
                             use_gemini=self._page_reader_allowed(), allow_full=allow_full)
                records = [r.to_dict() for r in res["records"]]
            except Exception as exc:  # noqa: BLE001
                say(f"[unified-metadata]   reconciliation could not read the printed names ({type(exc).__name__}: {exc})")
        rep = reconcile(os.path.basename(self.pdf), self.outcomes, records)
        for line in format_report(rep):
            say(line)
        write_report(rep, os.path.join(self.run_dir, os.path.splitext(os.path.basename(self.pdf))[0].strip()))
        return rep

    def covers_all_images(self, catalog_dir: str) -> bool:
        """True only if every image the extractor recorded for this PDF was already published tile by tile."""
        if self.failed:
            return False
        try:
            with open(os.path.join(catalog_dir, "images.csv"), newline="", encoding="utf-8") as f:
                keys = {(int(r["page"]), int(r["image_index"])) for r in csv.DictReader(f)}
        except (OSError, ValueError, KeyError):
            return False
        return bool(keys) and keys <= self.done

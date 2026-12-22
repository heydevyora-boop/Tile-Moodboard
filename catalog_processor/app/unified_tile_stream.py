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
        if self.profile is None:
            say(f"[unified-metadata] {os.path.basename(self.pdf)}: no catalogue profile, per-tile publishing skipped")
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

    def _names_for_page(self, page: int) -> List[Dict[str, Any]]:
        if page in self.pages:
            return self.pages[page]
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
                         pages=[page], use_gemini=False, allow_full=allow_full)
            recs = [r.to_dict() for r in res["records"]]
        except Exception as exc:  # noqa: BLE001 -- reported; the tile is still published without invented names
            say(f"[unified-metadata]   page {page}: names not read ({type(exc).__name__}: {exc})")
        self.pages[page] = recs
        return recs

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
            u = rep.get("unified_product_master") or {}
            wrote = int(u.get("inserted", 0)) + int(u.get("updated", 0)) + int(u.get("unchanged", 0))
            held = u.get("rejected") or []
            where = f"p{page} {os.path.basename(self.pdf)}"
            named = next((pr.product_name for pr in products if pr.product_name), None)
            overlap = None
            try:
                overlap = round(max([h.best_overlap(img, r.get("bbox")) for r in self._names_for_page(page)] or [0.0]), 3)
            except Exception:  # noqa: BLE001 -- diagnostics only
                pass
            page_names = sorted({r.get("product_name") for r in self._names_for_page(page) if r.get("product_name")})
            out = {"page": page, "image_index": idx, "image_file": image["filename"], "product_id": product_id, "drive": True,
                   "product_name": named, "best_overlap": overlap, "page_names": page_names, "reasons": []}
            if wrote and not u.get("errors") and not u.get("error"):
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
        if not self.blocked:
            try:                                            # ONE local text pass over the whole PDF (no Gemini, no Google)
                runner = self.name_runner
                if runner is None:
                    from app.product_name_backfill import run_catalog as runner
                stem = os.path.splitext(os.path.basename(self.pdf))[0].strip()
                allow_full = str(self.env.get(self.hook.ENV_ALLOW_FULL, "")).strip().lower() in self.hook._TRUE
                res = runner(self.pdf, self.profile, os.path.join(self.run_dir, stem, "names_all"), pages=None,
                             use_gemini=False, allow_full=allow_full)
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

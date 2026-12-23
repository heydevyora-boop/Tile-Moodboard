"""Run the catalogue pipeline (existing image extractor + Unified Metadata Engine + Drive/Sheets) on ANY folder.

    python run_folder.py                      -> asks for the folder path
    python run_folder.py "D:\\Catalogs\\Seron"  -> uses the path given
    python run_folder.py --dry-run "D:\\Seron"   -> TRUE dry-run: no Drive upload, no Sheets write, no backend/DB write;
                                                  writes local preview files (UNIFIED_PRODUCT_MASTER_PREVIEW.xlsx ...)
    python run_folder.py --setup-sheet        -> only creates/prepares the UNIFIED_PRODUCT_MASTER tab + its 34-column header
                                                  in the existing spreadsheet (no extraction, no data rows)
    python run_folder.py --check "D:\\Seron"  -> READ-ONLY diagnosis (seconds): switches, sheet tab state, profile + number of product
                                                  names the engine finds per PDF. Run it first when the tab stays empty.
    python run_folder.py --layout "D:\\Seron"   -> for every PDF without a verified profile: a small JSON of text positions/sizes + picture
                                                  rectangles (no pictures) and ONE zip of them all (output/profile_layout/seron_layouts.zip)
    python run_folder.py --sample "D:\\Seron"   -> for every PDF without a verified profile: a small trimmed copy (first pages + the most
                                                  product-like pages + last page) in output/profile_samples/, to build its profile from
    python run_folder.py --row PROD-XXXX       -> READ-ONLY: print the row the sheet really holds for that Product ID, with its
                                                 physical row number and its saved Brand / Product Name / Drive link
    python run_folder.py --compact            -> rows cleared by hand leave EMPTY rows behind, and new products land in that
                                                 gap in the middle of the tab. This deletes the empty rows only (CSV backup
                                                 first, asks YES), so every row sits together and new ones go at the end
    python run_folder.py --reset-sheet        -> ONLY when that tab still holds an OLDER layout: saves a local CSV backup, clears
                                                  that one tab and writes the 34-column header (asks YES first; --yes skips)
    python run_folder.py --live "D:\\Seron"      -> real run: Drive upload + rows into UNIFIED_PRODUCT_MASTER (existing
                                                  spreadsheet, one new tab). Needs GOOGLE_SHEET_ID in .env.

Same entry point the USB agent uses (app.unified_usb_hook.process_drive_with_unified). --dry-run / --live also switch the
unified workflow ON; without either flag the .env settings decide (UNIFIED_METADATA_ENABLED, UNIFIED_METADATA_DRY_RUN,
which defaults to a true dry-run).
"""
import os
import sys


def clean(path: str) -> str:
    return path.strip().strip('"').strip("'").strip()


def split_flags(argv):
    """-> (argv without mode flags, mode) with mode in (None, 'dry-run', 'live'); both flags together is an error."""
    mode, rest = None, []
    for a in argv:
        if a in ("--dry-run", "--live"):
            new = a[2:]
            if mode and mode != new:
                raise SystemExit("Use either --dry-run or --live, not both.")
            mode = new
        else:
            rest.append(a)
    return rest, mode


def apply_mode(mode, environ=os.environ) -> None:
    if mode:
        environ["UNIFIED_METADATA_ENABLED"] = "true"
        environ["UNIFIED_METADATA_DRY_RUN"] = "true" if mode == "dry-run" else "false"
    if mode == "live":              # a whole catalogue is the point of --live: read names from every page unless .env says otherwise
        from app.unified_live_defaults import apply_live_defaults
        apply_live_defaults(environ, env_file=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def resolve_folder(argv, ask=input) -> str:
    raw = " ".join(argv[1:]) if len(argv) > 1 else ask("Folder path: ")
    folder = clean(raw)
    if not folder:
        raise SystemExit("No folder path given.")
    if not os.path.isdir(folder):
        raise SystemExit(f"Folder not found: {folder}")
    return folder


def setup_sheet() -> None:
    """--setup-sheet: create the tab (if missing) and write its header (if empty). Uses the existing .env + Google auth."""
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    except ImportError:
        pass
    from app.unified_sheets_writer import SpreadsheetConfigError, resolve_spreadsheet_id
    try:
        sid = resolve_spreadsheet_id(os.environ, None)
    except SpreadsheetConfigError as exc:
        raise SystemExit(str(exc))
    from app.google_services import get_sheets_service
    from app.unified_product_master import resolve_worksheet_name
    from app.unified_sheet_setup import setup_unified_sheet
    res = setup_unified_sheet(get_sheets_service(), sid, resolve_worksheet_name(os.environ))
    print(f"UNIFIED_PRODUCT_MASTER setup: {res}")


def check_folder(folder: str, environ=None, service_factory=None, name_runner=None, say=print) -> dict:
    """--check: a READ-ONLY dry diagnosis (no Drive, no Gemini, no sheet write, a few seconds per catalogue) of what
    `--live` would do with this folder: the effective switches, the sheet tab, and for every PDF its profile, page scope and
    how many product names the metadata engine really finds. Answers "why is my tab empty?" before a 30-minute run."""
    import tempfile
    environ = dict(os.environ if environ is None else environ)
    env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    try:
        from dotenv import dotenv_values
        in_file = {k: v for k, v in dotenv_values(env_file).items() if v is not None} if os.path.isfile(env_file) else {}
    except ImportError:
        in_file = {}
    from app.unified_live_defaults import LIVE_DEFAULTS, apply_live_defaults
    effective = {**in_file, **environ}
    added = apply_live_defaults(effective, env_file)

    say("== 1. What `--live` will use ==")
    for key, _d in LIVE_DEFAULTS:
        src = "default (not set)" if key in added else (".env" if key in in_file and key not in environ else "environment")
        val = "true" if key == "UNIFIED_METADATA_ENABLED" else ("false" if key == "UNIFIED_METADATA_DRY_RUN" else effective.get(key))
        say(f"   {key} = {val}   [{'forced by --live' if key != 'UNIFIED_METADATA_ALLOW_FULL' else src}]")
    allow_full = str(effective.get("UNIFIED_METADATA_ALLOW_FULL", "")).strip().lower() in ("1", "true", "yes", "on")
    result = {"allow_full": allow_full, "pdfs": [], "sheet": None}
    from app.unified_product_master import UPM_COLUMNS, resolve_worksheet_name
    from app.unified_sheets_writer import SpreadsheetConfigError, check_worksheet, mask_id, resolve_spreadsheet_id
    say("== 2. Google Sheet ==")
    try:
        sid = resolve_spreadsheet_id(effective, None)
        tab = resolve_worksheet_name(effective)
        say(f"   spreadsheet {mask_id(sid)} / tab {tab}")
        factory = service_factory
        if factory is None:
            from app.google_services import get_sheets_service
            factory = get_sheets_service
        chk = check_worksheet(factory(), sid, tab)
        state = chk["state"]
        result["sheet"] = state
        say({"ok": f"   OK: the tab already has the {len(UPM_COLUMNS)}-column header",
             "upgradable": "   OK: the tab has the previous 34-column header; ONE column ('Extracted At') is added at the end at the start "
                           "of the run (no row is changed or cleared)",
             "empty": f"   OK: the tab is empty; the header ({len(UPM_COLUMNS)} columns) is written at the start of the run",
             "missing": "   OK: the tab does not exist yet; it is created at the start of the run",
             "incompatible": "   PROBLEM: the tab holds an OLDER layout -> run:  python run_folder.py --reset-sheet"}[state])
    except SpreadsheetConfigError as exc:
        say(f"   PROBLEM: {exc}")
    except Exception as exc:  # noqa: BLE001
        say(f"   could not read the sheet ({type(exc).__name__}: {exc}); Google access is checked again at run time")
    say("== 3. Catalogues in the folder ==")
    from app.unified_profile_match import fingerprint, match_profile
    pdfs = sorted(os.path.join(r, f) for r, _d, fs in os.walk(folder) for f in fs if f.lower().endswith(".pdf"))
    if not pdfs:
        say("   PROBLEM: no PDF found in this folder")
    report = []
    for pdf in pdfs:
        name = os.path.basename(pdf)
        m = match_profile(pdf)
        prof = m["profile"]
        item = {"pdf": name, "profile": (prof or {}).get("catalog_id"), "pages": m.get("pages"), "names": None, "basis": m.get("basis"),
                "evidence": m.get("evidence"), "reason": m.get("reason"), "fields": {}}
        result["pdfs"].append(item)
        report.append(item)
        if prof is None:
            say(f"   {name} ({item['pages'] or '?'} pages): UNSUPPORTED -> {m['reason']}")
            say("      images go to Drive, but NO text is written to the sheet (product text is never invented)")
            try:
                fp = fingerprint(pdf)
                item["fingerprint"] = fp
                say(f"      structure: {fp['images_total']} images, sizes printed {fp['sizes_printed'] or 'none'}, finish words "
                    f"{fp['finish_words'] or 'none'}, 'Preview of' pages {fp['preview_pages']}, text-less pages {fp['text_less_pages']}, "
                    f"seron={fp['signals']['seron']}, page titles {[t for _p, t in fp['page_titles'][:3]]}")
            except Exception as exc:  # noqa: BLE001
                say(f"      (structure could not be read: {type(exc).__name__})")
            continue
        say(f"   {name} ({item['pages'] or '?'} pages): profile {item['profile']} [{m['basis']}]")
        for ev in m["evidence"]:
            say(f"      evidence: {ev}")
        cap = prof.get("max_pages_without_approval")
        if cap and item["pages"] and item["pages"] > cap and not allow_full:
            item["reason"] = "page cap without UNIFIED_METADATA_ALLOW_FULL"
            say(f"      PROBLEM: {item['pages']} pages but the cap is {cap} and UNIFIED_METADATA_ALLOW_FULL is not true -> NO names would be read")
            continue
        runner = name_runner
        if runner is None:
            from app.product_name_backfill import run_catalog as runner
        try:
            res = runner(pdf, prof, tempfile.mkdtemp(), pages=None, use_gemini=False, allow_full=True)
            g = lambda r, k: r.get(k) if isinstance(r, dict) else getattr(r, k, None)       # NameRecord object or dict
            named = [r for r in res.get("records", []) if g(r, "record_type") in (None, "tile") and g(r, "product_name")]
            pages = sorted({int(g(r, "page")) for r in named})
            item["names"] = len(named)
            item["fields"] = {k: sum(1 for r in named if g(r, k)) for k in ("brand", "collection", "series_name", "size", "thickness",
                                                                          "finish", "colour_variant")}
            first = ", ".join(sorted({str(g(r, "product_name")) for r in named})[:4])
            say(f"      {len(named)} tile(s) with a printed Product Name on pages {pages[0] if pages else '-'}..{pages[-1] if pages else '-'} "
                f"(e.g. {first or 'none'})")
            say("      fields found (of those tiles): " + ", ".join(f"{k}={v}" for k, v in item["fields"].items()))
            if not named:
                item["reason"] = "the engine found no product name"
                say("      PROBLEM: the engine found no product name in this PDF")
        except Exception as exc:  # noqa: BLE001
            item["reason"] = f"name check failed: {type(exc).__name__}: {exc}"
            say(f"      name check failed ({type(exc).__name__}: {exc})")
    if report:
        try:
            import json
            import datetime
            outdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
            os.makedirs(outdir, exist_ok=True)
            path = os.path.join(outdir, "profile_check_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + ".json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"folder": folder, "pdfs": report}, fh, indent=2, ensure_ascii=False, default=str)
            say(f"   report for every PDF (send this file if a catalogue is unsupported): {path}")
        except OSError:
            pass
    say("== Verdict ==")
    supported = [i for i in result["pdfs"] if i["profile"]]
    say(f"   {len(supported)} of {len(pdfs)} PDF(s) supported (profile verified by text/filename), {sum(1 for i in supported if i['names'])} with product names found")
    ok = bool(pdfs) and result["sheet"] != "incompatible" and any(i["names"] for i in result["pdfs"])
    say("   READY: `python run_folder.py --live \"<folder>\"` will write rows (first rows appear at the first page that has names)."
        if ok else "   NOT READY: fix the PROBLEM line(s) above first.")
    result["ready"] = ok
    return result


def pick_sample_pages(page_scores, total, head=8, extra=8):
    """Pages for a profile-building sample: the first ``head`` pages (cover, brand/collection text, first products), the last
    page (legal/footer text) and the ``extra`` most product-like pages of the rest (most images + printed sizes)."""
    keep = set(range(min(head, total))) | {total - 1}
    rest = sorted((i for i in range(total) if i not in keep), key=lambda i: -page_scores[i])[:extra]
    return sorted(keep | set(rest))


def make_samples(folder: str, out_dir: str, say=print) -> list:
    """--sample: for every PDF WITHOUT a verified profile write a small trimmed copy (same pages, same layout, much smaller) that
    can be sent for building its profile. Read-only on the originals; nothing is uploaded anywhere."""
    import re
    import pymupdf
    from app.unified_profile_match import match_profile
    os.makedirs(out_dir, exist_ok=True)
    made = []
    for pdf in sorted(os.path.join(r, f) for r, _d, fs in os.walk(folder) for f in fs if f.lower().endswith(".pdf")):
        if match_profile(pdf)["profile"] is not None:
            continue
        with pymupdf.open(pdf) as src:
            n = len(src)
            scores = [len(src[i].get_image_info()) + 3 * len(re.findall(r"\d{2,4}\s*[xX×]\s*\d{2,4}", src[i].get_text())) for i in range(n)]
            pages = pick_sample_pages(scores, n)
            dst = pymupdf.open()
            for i in pages:
                dst.insert_pdf(src, from_page=i, to_page=i)
            stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.splitext(os.path.basename(pdf))[0]).strip("_")
            path = os.path.join(out_dir, f"{stem}__sample.pdf")
            dst.save(path, garbage=4, deflate=True)
            dst.close()
        made.append({"pdf": os.path.basename(pdf), "sample": path, "pages": [p + 1 for p in pages], "mb": round(os.path.getsize(path) / 1e6, 1)})
        say(f"   {os.path.basename(pdf)}: {len(pages)} of {n} pages -> {made[-1]['mb']} MB  (original pages {made[-1]['pages']})")
    say(f"   {len(made)} sample(s), {round(sum(m['mb'] for m in made), 1)} MB in total: {out_dir}")
    return made


def page_layout(page) -> dict:
    """What a profile needs from one page and nothing else: every printed text line with its position, size and font, and every
    picture's rectangle. No picture data, so the file stays small."""
    import pymupdf
    d = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)       # text only: never decodes the (huge) picture data
    lines, imgs = [], []
    for b in d.get("blocks", []):
        if b.get("type") == 1:
            imgs.append([round(v, 1) for v in b["bbox"]])
            continue
        for ln in b.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            lines.append({"t": "".join(s["text"] for s in spans).strip(), "b": [round(v, 1) for v in ln["bbox"]],
                          "sz": round(max(s["size"] for s in spans), 1), "f": spans[0].get("font", ""),
                          "c": spans[0].get("color", 0)})
    try:
        for info in page.get_image_info():
            r = [round(v, 1) for v in info["bbox"]]
            if r not in imgs:
                imgs.append(r)
    except Exception:  # noqa: BLE001
        pass
    return {"w": round(page.rect.width, 1), "h": round(page.rect.height, 1), "images": imgs, "lines": lines}


def make_layouts(folder: str, out_dir: str, say=print) -> list:
    """--layout: per PDF without a verified profile, a small JSON (text lines + positions + picture rectangles for ALL pages) and one
    zip of them all. Read-only on the originals; no picture data; nothing is uploaded anywhere."""
    import json
    import re
    import zipfile
    import pymupdf
    from app.unified_profile_match import match_profile
    os.makedirs(out_dir, exist_ok=True)
    made = []
    for pdf in sorted(os.path.join(r, f) for r, _d, fs in os.walk(folder) for f in fs if f.lower().endswith(".pdf")):
        if match_profile(pdf)["profile"] is not None:
            continue
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.splitext(os.path.basename(pdf))[0]).strip("_")
        path = os.path.join(out_dir, f"{stem}__layout.json")
        try:
            with pymupdf.open(pdf) as src:
                pages = []
                for i in range(len(src)):
                    try:
                        pages.append(dict(page=i + 1, **page_layout(src[i])))
                    except Exception as exc:  # noqa: BLE001  one bad page must not lose the whole PDF
                        pages.append({"page": i + 1, "error": f"{type(exc).__name__}: {exc}"})
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"pdf": os.path.basename(pdf), "pages": pages}, fh, ensure_ascii=False, separators=(",", ":"))
        except Exception as exc:  # noqa: BLE001  one bad PDF must not stop the others or the zip
            say(f"   {os.path.basename(pdf)}: SKIPPED ({type(exc).__name__}: {exc})")
            continue
        made.append({"pdf": os.path.basename(pdf), "file": path, "kb": round(os.path.getsize(path) / 1024), "pages": len(pages)})
        say(f"   {os.path.basename(pdf)}: {len(pages)} pages -> {made[-1]['kb']} KB")
    if made:
        zpath = os.path.join(out_dir, "seron_layouts.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for m in made:
                z.write(m["file"], os.path.basename(m["file"]))
        say(f"   {len(made)} layout file(s) -> ONE zip to send: {zpath} ({round(os.path.getsize(zpath) / 1e6, 1)} MB)")
    return made


def reset_sheet(assume_yes: bool = False, ask=input) -> None:
    """--reset-sheet: clears ONLY the UNIFIED_PRODUCT_MASTER tab (after saving a local CSV backup) and writes the current
    34-column header. Needed once when the tab still holds an older layout. Asks for YES first."""
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    except ImportError:
        pass
    from app.unified_sheets_writer import SpreadsheetConfigError, resolve_spreadsheet_id
    try:
        sid = resolve_spreadsheet_id(os.environ, None)
    except SpreadsheetConfigError as exc:
        raise SystemExit(str(exc))
    from app.unified_product_master import resolve_worksheet_name
    tab = resolve_worksheet_name(os.environ)
    if not assume_yes:
        ans = ask(f"This CLEARS every cell of the '{tab}' tab (a CSV backup is saved here first) and writes the new 34-column "
                  f"header. No other tab is touched. Type YES (or y) to continue: ")
        if ans.strip().lower() not in ("yes", "y"):
            raise SystemExit("Cancelled: nothing was changed.")
    from app.google_services import get_sheets_service
    from app.unified_sheet_setup import reset_unified_sheet
    res = reset_unified_sheet(get_sheets_service(), sid, tab, backup_dir=os.path.dirname(os.path.abspath(__file__)))
    print(f"UNIFIED_PRODUCT_MASTER reset: {res}")


def show_rows(wanted, say=print) -> list:
    """--row PROD-... [PROD-... ...]: print the rows the EXISTING sheet really holds for those Product IDs.

    READ-ONLY: it reads the tab and prints what is saved, with the physical row number. Nothing is written. Use it
    to answer "is my product actually in the sheet, and where?" without trusting any status message.
    """
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    except ImportError:
        pass
    from app.unified_sheets_writer import SheetsApiClient, SpreadsheetConfigError, resolve_spreadsheet_id
    from app.unified_product_master import IDX, UPM_COLUMNS, resolve_worksheet_name
    try:
        sid = resolve_spreadsheet_id(os.environ, None)
    except SpreadsheetConfigError as exc:
        raise SystemExit(str(exc))
    tab = resolve_worksheet_name(os.environ)
    from app.google_services import get_sheets_service
    client = SheetsApiClient(get_sheets_service(), sid, tab)
    header = client.get_header() or []
    rows = client.get_rows()
    say(f"   spreadsheet {sid[:4]}...{sid[-4:]} / tab {tab}")
    say(f"   header: {len(header)} column(s)" + ("" if list(header) == list(UPM_COLUMNS) else "  [NOT the 35-column layout]"))
    last = 1 + len(rows)
    filled = sum(1 for r in rows if any(str(c).strip() for c in r))
    say(f"   the tab holds {filled} row(s) with data; the last row it reaches is {last}")
    if filled < len(rows):
        say(f"   NOTE: {len(rows) - filled} row(s) in between are blank (cells cleared by hand). New rows are written "
            f"AFTER row {last}, not into that gap.")
    out = []
    for uid in wanted:
        hit = next(((n, r) for n, r in enumerate(rows, start=2)
                    if len(r) > IDX["Product ID"] and str(r[IDX["Product ID"]]).strip() == uid), None)
        if hit is None:
            say(f"\n   {uid}: NOT in this tab")
            out.append({"product_id": uid, "row": None})
            continue
        n, r = hit
        r = list(r) + [""] * (len(UPM_COLUMNS) - len(r))
        say(f"\n   {uid}: row {n}")
        for col in ("Brand", "Product Name", "Catalogue", "Collection", "Series", "Size", "Thickness", "Finish",
                    "Colour / Variant", "Product Code / SKU", "Drive Link", "PDF Name", "Method",
                    "Verification Status", "Flags", "Extracted At"):
            if col in IDX:
                say(f"      {col:20} {str(r[IDX[col]])[:88]!r}")
        out.append({"product_id": uid, "row": n, "values": dict(zip(UPM_COLUMNS, r))})
    return out


def compact_sheet(assume_yes: bool = False, ask=input, say=print) -> dict:
    """--compact: delete the EMPTY rows of UNIFIED_PRODUCT_MASTER so every row sits together, at the end.

    Rows cleared by hand stay in place as empty rows. Data then sits in two blocks with a gap between them, and a
    product written into that gap is invisible to anyone scrolling to the end of the sheet. This deletes only the
    empty rows; Google moves the rest up. Every row that holds anything, and every Product ID, stays as it is.
    A CSV backup of the whole tab is written here first. Asks for YES.
    """
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    except ImportError:
        pass
    from app.unified_sheets_writer import SpreadsheetConfigError, resolve_spreadsheet_id
    try:
        sid = resolve_spreadsheet_id(os.environ, None)
    except SpreadsheetConfigError as exc:
        raise SystemExit(str(exc))
    from app.google_services import get_sheets_service
    from app.unified_product_master import resolve_worksheet_name
    from app.unified_sheet_compact import compact_unified_sheet, plan_compaction
    service = get_sheets_service()
    tab = resolve_worksheet_name(os.environ)
    plan = plan_compaction(service, sid, tab)
    say(f"   tab {plan['tab']}: {plan['rows_with_data']} row(s) with data, last row {plan['last_row']}")
    if not plan["blank_runs"]:
        say("   There is no gap: every row is already together. Nothing to do.")
        return plan
    say(f"   {plan['blank_rows']} EMPTY row(s) sit between them:")
    for a, b in plan["blank_runs"][:10]:
        say(f"      rows {a}-{b}" if b > a else f"      row {a}")
    if len(plan["blank_runs"]) > 10:
        say(f"      ... and {len(plan['blank_runs']) - 10} more run(s)")
    say(f"   After this, the data ends at row {plan['last_row'] - plan['blank_rows']} and new products are written "
        f"right after it, where you are looking.")
    if not assume_yes:
        ans = ask(f"Delete those {plan['blank_rows']} EMPTY row(s) from '{plan['tab']}'? Rows that hold anything are "
                  f"NOT touched and a CSV backup is saved here first. No other tab is read or written. Type YES (or y): ")
        if ans.strip().lower() not in ("yes", "y"):
            raise SystemExit("Cancelled: nothing was changed.")
    res = compact_unified_sheet(service, sid, tab, backup_dir=os.path.dirname(os.path.abspath(__file__)))
    say(f"   done: {res['deleted_rows']} empty row(s) deleted, data now ends at row {res['last_row']}, "
        f"the next product goes to row {res['next_row']}")
    say(f"   backup: {res['backup']}")
    return res


def main(argv=None) -> None:
    from app.network_hint import friendly_network_errors
    with friendly_network_errors():     # a blocked Google connection is said in words, not a 60-line traceback
        _main(argv)


def _main(argv=None) -> None:
    from app.console_utf8 import ensure_utf8_console
    ensure_utf8_console()           # same as `python -X utf8`: piped/redirected output never dies on a non-ASCII character
    args = sys.argv if argv is None else argv
    if "--layout" in args:
        rest = [a for a in args if a != "--layout"]
        make_layouts(resolve_folder(rest), os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", "profile_layout"))
        return
    if "--sample" in args:
        rest = [a for a in args if a != "--sample"]
        make_samples(resolve_folder(rest), os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", "profile_samples"))
        return
    if "--compact" in args:
        compact_sheet(assume_yes=("--yes" in args))
        return
    if "--row" in args:
        ids = [a for a in args[args.index("--row") + 1:] if not a.startswith("--")]
        if not ids:
            raise SystemExit('give at least one Product ID, e.g.  python run_folder.py --row PROD-B7B00EB50160')
        show_rows(ids)
        return
    if "--check" in args:
        rest = [a for a in args if a != "--check"]
        try:
            from dotenv import load_dotenv
            load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
        except ImportError:
            pass
        check_folder(resolve_folder(rest))
        return
    if "--reset-sheet" in args:
        reset_sheet(assume_yes="--yes" in args)
        return
    if "--setup-sheet" in args:
        setup_sheet()
        return
    rest, mode = split_flags(args)
    folder = resolve_folder(rest)
    apply_mode(mode)                                   # before the import: .env never overrides an already-set variable
    from app.unified_usb_hook import process_drive_with_unified   # imports main_step6_complete, which loads .env
    print(f"Processing folder: {folder}")
    process_drive_with_unified(folder)


if __name__ == "__main__":
    main()

"""Run the catalogue pipeline (existing image extractor + Unified Metadata Engine + Drive/Sheets) on ANY folder.

    python run_folder.py                      -> asks for the folder path
    python run_folder.py "D:\\Catalogs\\Seron"  -> uses the path given
    python run_folder.py --dry-run "D:\\Seron"   -> TRUE dry-run: no Drive upload, no Sheets write, no backend/DB write;
                                                  writes local preview files (UNIFIED_PRODUCT_MASTER_PREVIEW.xlsx ...)
    python run_folder.py --setup-sheet        -> only creates/prepares the UNIFIED_PRODUCT_MASTER tab + its 34-column header
                                                  in the existing spreadsheet (no extraction, no data rows)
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


def main(argv=None) -> None:
    from app.console_utf8 import ensure_utf8_console
    ensure_utf8_console()           # same as `python -X utf8`: piped/redirected output never dies on a non-ASCII character
    args = sys.argv if argv is None else argv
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

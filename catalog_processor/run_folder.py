"""Run the catalogue pipeline (existing image extractor + Unified Metadata Engine + Drive/Sheets) on ANY folder.

    python run_folder.py                      -> asks for the folder path
    python run_folder.py "D:\\Catalogs\\Seron"  -> uses the path given
    python run_folder.py --dry-run "D:\\Seron"   -> TRUE dry-run: no Drive upload, no Sheets write, no backend/DB write;
                                                  writes local preview files (UNIFIED_PRODUCT_MASTER_PREVIEW.xlsx ...)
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


def resolve_folder(argv, ask=input) -> str:
    raw = " ".join(argv[1:]) if len(argv) > 1 else ask("Folder path: ")
    folder = clean(raw)
    if not folder:
        raise SystemExit("No folder path given.")
    if not os.path.isdir(folder):
        raise SystemExit(f"Folder not found: {folder}")
    return folder


def main(argv=None) -> None:
    rest, mode = split_flags(sys.argv if argv is None else argv)
    folder = resolve_folder(rest)
    apply_mode(mode)                                   # before the import: .env never overrides an already-set variable
    from app.unified_usb_hook import process_drive_with_unified   # imports main_step6_complete, which loads .env
    print(f"Processing folder: {folder}")
    process_drive_with_unified(folder)


if __name__ == "__main__":
    main()

"""Run the catalogue pipeline (existing image extractor + Unified Metadata Engine + Drive/Sheets) on ANY folder.

    python run_folder.py                      -> asks for the folder path
    python run_folder.py "D:\\Catalogs\\Seron"  -> uses the path given

Same entry point the USB agent uses (app.unified_usb_hook.process_drive_with_unified). Metadata is only added when
UNIFIED_METADATA_ENABLED=true in .env; UNIFIED_METADATA_DRY_RUN=true (default) writes nothing to Google Sheets.
"""
import os
import sys


def clean(path: str) -> str:
    return path.strip().strip('"').strip("'").strip()


def resolve_folder(argv, ask=input) -> str:
    raw = " ".join(argv[1:]) if len(argv) > 1 else ask("Folder path: ")
    folder = clean(raw)
    if not folder:
        raise SystemExit("No folder path given.")
    if not os.path.isdir(folder):
        raise SystemExit(f"Folder not found: {folder}")
    return folder


def main(argv=None) -> None:
    folder = resolve_folder(sys.argv if argv is None else argv)
    from app.unified_usb_hook import process_drive_with_unified   # imports main_step6_complete, which loads .env
    print(f"Processing folder: {folder}")
    process_drive_with_unified(folder)


if __name__ == "__main__":
    main()

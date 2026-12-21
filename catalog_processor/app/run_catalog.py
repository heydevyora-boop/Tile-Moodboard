from pathlib import Path

# Every catalogue command goes through the ONE shared unified orchestration (app/unified_orchestrator.py). It runs this
# pipeline's own extraction (app.catalog_pipeline.process_catalog) unchanged and then applies the Unified Metadata Engine and
# publishes to UNIFIED_PRODUCT_MASTER. With UNIFIED_METADATA_ENABLED off it is a plain pass-through to process_catalog.
from app.unified_orchestrator import (
    process_catalog_with_unified as process_catalog
)


def main():

    print()
    print("=" * 60)
    print("CATALOG PROCESSOR")
    print("=" * 60)

    pdf_input = input(
        "\nEnter the full PDF path:\n> "
    ).strip().strip('"')

    pdf_path = Path(
        pdf_input
    )

    if not pdf_path.exists():

        print(
            "\nERROR: PDF not found."
        )

        return

    if pdf_path.suffix.lower() != ".pdf":

        print(
            "\nERROR: Please select a PDF."
        )

        return

    print()
    print(
        f"Selected PDF:\n{pdf_path}"
    )

    confirmation = input(
        "\nStart processing? (yes/no): "
    ).strip().lower()

    if confirmation not in [
        "yes",
        "y"
    ]:

        print(
            "Processing cancelled."
        )

        return

    try:

        process_catalog(
            pdf_path=pdf_path,
            output_root="output"
        )

    except Exception as error:

        print()
        print(
            "=" * 60
        )

        print(
            "PROCESSING FAILED"
        )

        print(
            "=" * 60
        )

        print(
            error
        )


if __name__ == "__main__":
    import sys
    from app.console_utf8 import ensure_utf8_console
    from app.unified_live_defaults import apply_live_defaults
    ensure_utf8_console()           # same as `python -X utf8`: piped/redirected output never dies on a non-ASCII character
    apply_live_defaults(env_file=str(Path(__file__).resolve().parent.parent / ".env"), argv=sys.argv)   # live unless .env/--dry-run says otherwise
    main()
import os
import subprocess
import sys


def run_command(
    command,
    step_name
):

    print()
    print("=" * 70)
    print(
        f"RUNNING: {step_name}"
    )
    print("=" * 70)

    print(
        "Command:",
        " ".join(command)
    )

    try:

        # children inherit UTF-8 output (same as `python -X utf8`) so piping this command never kills a step on a non-ASCII char
        child_env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")

        result = subprocess.run(
            command,
            check=False,
            env=child_env
        )

        if result.returncode != 0:

            print()
            print(
                f"STEP FAILED: "
                f"{step_name}"
            )

            return False

        print()
        print(
            f"STEP COMPLETED: "
            f"{step_name}"
        )

        return True

    except Exception as error:

        print()
        print(
            f"STEP ERROR: "
            f"{step_name}"
        )

        print(
            error
        )

        return False


def main():

    print()
    print("=" * 70)
    print("CATALOG PROCESSING PRODUCTION PIPELINE")
    print("=" * 70)

    # --------------------------------------------------------
    # STEP 1
    # --------------------------------------------------------

    success = run_command(
        [
            sys.executable,
            "-m",
            "app.run_all_catalogs",
        ],
        "PROCESS ALL CATALOGS"
    )

    if not success:

        print()
        print(
            "Production pipeline stopped."
        )

        return

    # --------------------------------------------------------
    # STEP 2
    # --------------------------------------------------------

    success = run_command(
        [
            sys.executable,
            "-m",
            "app.product_master",
        ],
        "PRODUCT MASTER / INHERITANCE"
    )

    if not success:

        print()
        print(
            "Product master step failed."
        )

        return

    # --------------------------------------------------------
    # COMPLETE
    # --------------------------------------------------------

    print()
    print("=" * 70)
    print("PRODUCTION PIPELINE COMPLETED")
    print("=" * 70)


if __name__ == "__main__":

    from pathlib import Path
    from app.console_utf8 import ensure_utf8_console
    from app.unified_live_defaults import apply_live_defaults
    ensure_utf8_console()
    apply_live_defaults(env_file=str(Path(__file__).resolve().parent.parent / ".env"), argv=sys.argv)   # children inherit it

    main()
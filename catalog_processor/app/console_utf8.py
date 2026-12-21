"""One console-encoding rule for every catalogue command.

On Windows a pipe or redirect (`... | Tee-Object run.log`, `> run.log`) makes Python's stdout/stderr cp1252, and the first
non-ASCII character in a log line (the "✓" / "→" the pipeline prints) raises UnicodeEncodeError and kills the run. This is
exactly what `python -X utf8 ...` avoids. `ensure_utf8_console()` gives every entry point the same behaviour without the flag.

Safe to call any number of times, on any stream (a stream that cannot be reconfigured is left alone), and it never changes
what is printed, only how it is encoded (unencodable characters become '?' instead of raising).
"""
import sys


def ensure_utf8_console(streams=None) -> bool:
    """Reconfigure stdout/stderr (or the given streams) to UTF-8 with errors='replace'. True when any stream was changed."""
    changed = False
    for stream in (streams if streams is not None else (sys.stdout, sys.stderr)):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        if str(getattr(stream, "encoding", "") or "").lower().replace("_", "-") == "utf-8" \
                and getattr(stream, "errors", None) == "replace":
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
            changed = True
        except Exception:
            pass
    return changed

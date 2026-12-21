"""Manual catalogue commands run LIVE by default (images -> Google Drive, text -> UNIFIED_PRODUCT_MASTER).

Used by `main_step6_complete.py --pipeline`, `run_folder.py --live`, `app/run_all_catalogs.py`, `app/run_catalog.py` and
`app/run_production.py`. For each of the three switches a value that is ALREADY set (process environment or the project's
.env) always wins; only a missing one gets the live default:

    UNIFIED_METADATA_ENABLED=true   UNIFIED_METADATA_DRY_RUN=false   UNIFIED_METADATA_ALLOW_FULL=true

`--dry-run` on the command line forces a true dry-run instead (no Drive / Sheets / backend / DB writes). The background USB
agent is NOT touched: it keeps following the .env.
"""
from __future__ import annotations

import os
from typing import Dict, Optional, Sequence

LIVE_DEFAULTS = (("UNIFIED_METADATA_ENABLED", "true"), ("UNIFIED_METADATA_DRY_RUN", "false"),
                 ("UNIFIED_METADATA_ALLOW_FULL", "true"))
_TRUE = ("1", "true", "yes", "on")


def _env_file_values(env_file: Optional[str]) -> Dict[str, str]:
    if not env_file or not os.path.isfile(env_file):
        return {}
    try:
        from dotenv import dotenv_values
        return {k: v for k, v in dotenv_values(env_file).items() if v is not None}
    except ImportError:                                   # python-dotenv missing: plain KEY=VALUE lines are enough here
        out: Dict[str, str] = {}
        with open(env_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.replace("export ", "").strip()] = v.strip().strip('"').strip("'")
        return out


def apply_live_defaults(environ: Optional[Dict[str, str]] = None, env_file: Optional[str] = None,
                        argv: Optional[Sequence[str]] = None) -> Dict[str, str]:
    """Fill the missing switches (see module doc) and return what was set. Idempotent."""
    environ = os.environ if environ is None else environ
    argv = list(argv or [])
    in_file = _env_file_values(env_file)
    set_now: Dict[str, str] = {}
    if "--dry-run" in argv:
        for k, v in (("UNIFIED_METADATA_ENABLED", "true"), ("UNIFIED_METADATA_DRY_RUN", "true")):
            environ[k] = v
            set_now[k] = v
        return set_now
    for key, default in LIVE_DEFAULTS:
        if key in environ or key in in_file:
            continue
        if key == "UNIFIED_METADATA_ALLOW_FULL":
            dry = str(environ.get("UNIFIED_METADATA_DRY_RUN", in_file.get("UNIFIED_METADATA_DRY_RUN", ""))).strip().lower() in _TRUE
            if dry:
                continue
        environ[key] = default
        set_now[key] = default
    return set_now

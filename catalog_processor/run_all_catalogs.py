"""Convenience entry point: `python run_all_catalogs.py` runs app/run_all_catalogs.py exactly as `python -m app.run_all_catalogs` does (same UME orchestration,
live defaults, UTF-8 console). No logic lives here."""
import os
import runpy
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.network_hint import friendly_network_errors    # a blocked Google connection is said in words, not a traceback

with friendly_network_errors():
    runpy.run_module("app.run_all_catalogs", run_name="__main__", alter_sys=True)

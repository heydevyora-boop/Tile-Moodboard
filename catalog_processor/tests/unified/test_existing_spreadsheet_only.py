"""UNIFIED_PRODUCT_MASTER is a TAB inside the EXISTING Google Spreadsheet -- never a new spreadsheet file.

Fakes only (no network, no credentials). The fake service records every spreadsheetId it is addressed with and every
``spreadsheets().create`` call, so a second spreadsheet would show up as a second id or a SPREADSHEET_CREATE call."""
import copy
import pathlib
import re
import unittest

from app import unified_product_master as M
from app import unified_publish as PUB
from app.unified_sheets_writer import (ENV_SPREADSHEET_ID, SpreadsheetConfigError, SpreadsheetCreationForbidden,
                                       check_worksheet, ensure_unified_tab, forbid_spreadsheet_creation, mask_id,
                                       resolve_spreadsheet_id)
from tests.unified.fakes_google import FakeGoogleService, legacy_master_header
from tests.unified.test_publish_flow import (HEADER, LIVE, SHEET, LiveEnv, NoNet, last_publish, new_service, upm)

CP = pathlib.Path(__file__).resolve().parents[2]


def creates(svc):
    return [c for c in svc.calls if c[0] == "SPREADSHEET_CREATE"]


def add_sheets(svc):
    return [c for c in svc.calls if c[0] == "batchUpdate"]


class SpreadsheetIdentity(NoNet):
    def test_unified_writer_uses_the_same_spreadsheet_id_as_the_master_writer(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go()
        self.assertEqual(svc.ids, {SHEET})                      # MASTER read-back, MASTER enrichment AND the new tab: ONE id
        self.assertEqual(last_publish(e)["spreadsheet"]["creates_spreadsheet"], False)
        self.assertEqual(creates(svc), [])

    def test_the_id_comes_from_the_variable_the_legacy_master_writer_reads(self):
        legacy = (CP / "main_step6_complete.py").read_text(encoding="utf-8")
        self.assertRegex(legacy, r'GOOGLE_SHEET_ID\s*=\s*os\.getenv\(\s*"GOOGLE_SHEET_ID"')
        self.assertEqual(ENV_SPREADSHEET_ID, "GOOGLE_SHEET_ID")
        self.assertEqual(resolve_spreadsheet_id({"GOOGLE_SHEET_ID": " 1AbC_def-GHI "}), "1AbC_def-GHI")
        hook = (CP / "app" / "unified_usb_hook.py").read_text(encoding="utf-8")
        self.assertIn("legacy_mod.GOOGLE_SHEET_ID", hook)       # the hook hands over the legacy module's own value

    def test_report_masks_the_id(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(spreadsheet_id="1AbCdEfGhIjKlMnOp")
        self.assertEqual(last_publish(e)["spreadsheet"]["id"], "1AbC...MnOp")
        self.assertEqual(mask_id("short"), "short")

    def test_a_tab_name_or_blank_is_not_a_spreadsheet_id(self):
        for bad in ("", "   ", "UNIFIED_PRODUCT_MASTER", "unified_product_master", "my sheet"):
            with self.assertRaises(SpreadsheetConfigError):
                resolve_spreadsheet_id({"GOOGLE_SHEET_ID": bad})
        with self.assertRaises(SpreadsheetConfigError):
            resolve_spreadsheet_id({"GOOGLE_SHEET_ID": "MY_TAB", "UNIFIED_PRODUCT_MASTER_WORKSHEET": "MY_TAB"})
        with self.assertRaises(SpreadsheetConfigError):
            resolve_spreadsheet_id({})


class TabInsideExistingSpreadsheet(NoNet):
    def test_missing_tab_creates_only_that_tab_in_the_existing_spreadsheet(self):
        svc = new_service()
        before = copy.deepcopy(svc.tabs)
        LiveEnv(self, svc).go()
        adds = add_sheets(svc)
        self.assertEqual(len(adds), 1)
        reqs = adds[0][1]["requests"]
        self.assertEqual([list(r) for r in reqs], [["addSheet"]])
        self.assertEqual(reqs[0]["addSheet"]["properties"]["title"], "UNIFIED_PRODUCT_MASTER")
        self.assertEqual(set(svc.tabs) - set(before), {"UNIFIED_PRODUCT_MASTER"})
        for tab in ("BRANDS", "SETTINGS"):
            self.assertEqual(svc.tabs[tab], before[tab])
        self.assertEqual(svc.ids, {SHEET})
        self.assertEqual(creates(svc), [])

    def test_configured_worksheet_title_is_only_a_tab_title(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(env=dict(LIVE, UNIFIED_PRODUCT_MASTER_WORKSHEET="UNIFIED_PRODUCT_MASTER_V2"))
        self.assertIn("UNIFIED_PRODUCT_MASTER_V2", svc.tabs)
        self.assertEqual(svc.ids, {SHEET})
        self.assertEqual(creates(svc), [])

    def test_existing_tab_is_reused_not_recreated(self):
        svc = new_service()
        svc.tabs["UNIFIED_PRODUCT_MASTER"] = [list(M.UPM_COLUMNS)]
        LiveEnv(self, svc).go()
        self.assertEqual(add_sheets(svc), [])
        self.assertEqual(len(upm(svc)), 3)
        self.assertEqual(creates(svc), [])

    def test_existing_tabs_keep_their_contents_and_only_engine_cells_change_in_master(self):
        svc = new_service()
        before = copy.deepcopy(svc.tabs)
        e = LiveEnv(self, svc)
        e.go()
        for tab in ("BRANDS", "SETTINGS"):
            self.assertEqual(svc.tabs[tab], before[tab])
        self.assertEqual(svc.tabs["MASTER"][0], before["MASTER"][0])          # header untouched
        engine = {HEADER.index(c) for c in ("Product Name", "SKU / Product Code", "Finish Extracted", "Dimensions",
                                           "Length", "Width", "Thickness")}
        for row in svc.tabs["MASTER"][1:]:                                     # rows the legacy fake appended during the run
            for i, v in enumerate(row):
                if i not in engine:
                    self.assertEqual(v, row[i])
        self.assertTrue(all(len(r) == len(HEADER) for r in svc.tabs["MASTER"]))

    def test_no_other_structural_request_is_ever_issued(self):
        svc = new_service()
        LiveEnv(self, svc).go()
        for c in add_sheets(svc):
            for r in c[1]["requests"]:
                self.assertEqual(list(r), ["addSheet"])


class SchemaGate(NoNet):
    def test_header_written_is_exactly_the_55_column_schema(self):
        svc = new_service()
        LiveEnv(self, svc).go()
        header = svc.tabs["UNIFIED_PRODUCT_MASTER"][0]
        self.assertEqual(len(header), len(M.UPM_COLUMNS))
        self.assertEqual(header, list(M.UPM_COLUMNS))
        self.assertEqual(check_worksheet(svc, SHEET, "UNIFIED_PRODUCT_MASTER")["state"], "ok")

    def test_wrong_or_reordered_header_is_refused_and_nothing_is_written(self):
        for bad in (list(M.UPM_COLUMNS)[:-2], list(reversed(M.UPM_COLUMNS)), list(M.UPM_COLUMNS) + ["Extra"]):      # NOT the exact 34-column layout (that one is upgraded)
            svc = new_service()
            svc.tabs["UNIFIED_PRODUCT_MASTER"] = [bad]
            e = LiveEnv(self, svc)
            e.go(env=dict(LIVE, UNIFIED_STOP_ON_OLD_SHEET_LAYOUT="false"))      # writer-level refusal (the run-level stop is tested elsewhere)
            self.assertEqual(svc.tabs["UNIFIED_PRODUCT_MASTER"], [bad])
            self.assertEqual(add_sheets(svc), [])
            self.assertEqual(last_publish(e)["worksheet_plan"]["schema"], "incompatible")
            self.assertEqual(creates(svc), [])


class Repeatability(NoNet):
    def test_repeated_runs_create_one_tab_and_no_duplicate_rows(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go()
        first_rows = copy.deepcopy(svc.tabs["UNIFIED_PRODUCT_MASTER"])
        e.go()
        e.go()
        self.assertEqual(len(add_sheets(svc)), 1)
        self.assertEqual(list(svc.tabs).count("UNIFIED_PRODUCT_MASTER"), 1)
        ids = [r["Product ID"] for r in upm(svc)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(upm(svc)), 3)
        self.assertEqual([r[:2] for r in svc.tabs["UNIFIED_PRODUCT_MASTER"]], [r[:2] for r in first_rows])
        self.assertEqual(creates(svc), [])


class NoSpreadsheetCreation(NoNet):
    def test_the_guard_blocks_spreadsheets_create(self):
        svc = FakeGoogleService({"MASTER": []})
        with self.assertRaises(SpreadsheetCreationForbidden):
            forbid_spreadsheet_creation(svc).spreadsheets().create(body={"properties": {"title": "x"}})
        self.assertEqual(creates(svc), [])
        self.assertEqual(forbid_spreadsheet_creation(svc).spreadsheets().get(spreadsheetId="S").execute()["sheets"][0]
                         ["properties"]["title"], "MASTER")      # everything else still delegates

    def test_ensure_unified_tab_goes_through_the_guard(self):
        svc = FakeGoogleService({"MASTER": [["h"]]})
        plan = ensure_unified_tab(svc, SHEET, create=True, allow_live_google=True)
        self.assertTrue(plan["created"])
        self.assertEqual(creates(svc), [])

    def test_no_production_module_contains_a_spreadsheet_create_call(self):
        pat = re.compile(r"\.create\s*\(|spreadsheets\(\)\s*\.\s*create|openpyxl|gspread\.[a-z_]*create|create_spreadsheet")
        for path in sorted((CP / "app").glob("unified_*.py")):
            if path.name == "unified_sheets_writer.py":
                text = path.read_text(encoding="utf-8")
                # the one mention is the guard that RAISES on create(); it must not call it
                self.assertNotIn("spreadsheets().create(", text.replace("spreadsheets().create is forbidden", ""))
                continue
            text = path.read_text(encoding="utf-8")
            hits = [m.group(0) for m in pat.finditer(text)]
            if path.name in ("unified_staging_writer.py", "unified_dry_run.py"):    # local xlsx files, not Google
                hits = [h for h in hits if h != "openpyxl"]
            self.assertEqual(hits, [], f"{path.name}: {hits}")


class MissingConfiguration(NoNet):
    def test_live_without_spreadsheet_id_is_a_configuration_error_and_writes_nothing(self):
        svc = new_service()
        before = copy.deepcopy(svc.tabs)
        factory_calls = []
        e = LiveEnv(self, svc)
        e.go(spreadsheet_id="", service_factory=lambda: factory_calls.append(1) or svc)
        rep = last_publish(e)
        self.assertIn("GOOGLE_SHEET_ID", rep["configuration_error"])
        self.assertFalse(rep["live_writes"])
        self.assertEqual(factory_calls, [])                    # no client was even built
        for tab in ("BRANDS", "SETTINGS"):
            self.assertEqual(svc.tabs[tab], before[tab])
        self.assertNotIn("UNIFIED_PRODUCT_MASTER", svc.tabs)
        self.assertEqual(svc.calls, [])                        # not one Sheets API call (the legacy fake writes rows directly)
        self.assertEqual(creates(svc), [])

    def test_tab_name_given_as_the_spreadsheet_id_is_refused(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(spreadsheet_id="UNIFIED_PRODUCT_MASTER")
        self.assertIn("configuration_error", last_publish(e))
        self.assertEqual(svc.calls, [])

    def test_inaccessible_spreadsheet_is_reported_and_no_replacement_is_created(self):
        class Denied(FakeGoogleService):
            def get(self, spreadsheetId=None, fields=None, **kw):
                self.calls.append(("sheets.get", spreadsheetId))
                raise PermissionError("403 caller does not have access")
        svc = Denied({"MASTER": [list(HEADER)]})
        e = LiveEnv(self, svc)
        e.go()
        self.assertEqual(creates(svc), [])
        self.assertNotIn("UNIFIED_PRODUCT_MASTER", svc.tabs)
        self.assertEqual(add_sheets(svc), [])

    def test_dry_run_default_needs_no_spreadsheet_at_all(self):
        rep = PUB.publish_unified([], {}, env={}, dry_run=True)
        self.assertNotIn("configuration_error", rep)
        self.assertFalse(rep["live_writes"])


if __name__ == "__main__":
    unittest.main()

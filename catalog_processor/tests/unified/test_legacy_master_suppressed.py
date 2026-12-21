"""With the unified workflow ON and live, the extractor's own rows must NOT reach the legacy MASTER tab."""
import types
import unittest

from app import unified_orchestrator as O


class Suppression(unittest.TestCase):
    def mod(self):
        m = types.SimpleNamespace(DRIVE_UPLOAD_LISTENER=None, written=[], uploaded=[])
        m.append_product = lambda **k: m.written.append(k)
        m.upload_file = lambda *a, **k: m.uploaded.append(a)
        return m

    def run_flow(self, m, env, kind="usb"):
        def legacy():
            m.append_product(product_id="P1")
            m.upload_file("svc", "x.png")
            return "RESULT"
        return O.run_unified_flow(legacy, env=env, listener_module=m, boundary_module=m, boundary_kind=kind,
                                  prepare_stage=lambda r, c, d: None)

    def test_live_unified_run_writes_no_master_rows_but_still_uploads(self):
        m = self.mod()
        out = self.run_flow(m, {"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false"})
        self.assertEqual(out, "RESULT")
        self.assertEqual(m.written, [])                 # nothing for MASTER
        self.assertEqual(len(m.uploaded), 1)            # Drive upload untouched

    def test_function_is_restored_afterwards(self):
        m = self.mod(); orig = m.append_product
        self.run_flow(m, {"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false"})
        self.assertIs(m.append_product, orig)

    def test_explicit_opt_in_restores_legacy_rows(self):
        m = self.mod()
        self.run_flow(m, {"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false",
                          "UNIFIED_LEGACY_MASTER_WRITES": "true"})
        self.assertEqual(len(m.written), 1)

    def test_flag_off_keeps_legacy_behaviour_exactly(self):
        m = self.mod()
        self.run_flow(m, {})
        self.assertEqual(len(m.written), 1)

    def test_restored_even_when_the_legacy_run_crashes(self):
        m = self.mod(); orig = m.append_product

        def boom():
            raise RuntimeError("x")
        with self.assertRaises(RuntimeError):
            O.run_unified_flow(boom, env={"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false"},
                               listener_module=m, boundary_module=m, boundary_kind="usb",
                               prepare_stage=lambda r, c, d: None, can_stage_after_failure=False)
        self.assertIs(m.append_product, orig)

    def test_cli_route_suppresses_its_sheet_writers(self):
        m = types.SimpleNamespace(DRIVE_UPLOAD_LISTENER=None, rows=[])
        m._append_sheet_record = lambda *a, **k: m.rows.append(1)
        m.append_product_row = lambda *a, **k: m.rows.append(2)

        def legacy():
            m._append_sheet_record(); m.append_product_row()
        O.run_unified_flow(legacy, env={"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false"},
                           listener_module=m, boundary_module=m, boundary_kind="cli", prepare_stage=lambda r, c, d: None)
        self.assertEqual(m.rows, [])


if __name__ == "__main__":
    unittest.main()

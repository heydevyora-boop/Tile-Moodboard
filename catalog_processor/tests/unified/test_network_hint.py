"""A blocked connection to Google must read as a blocked connection, and a real fault must still be a real fault.

The owner's run ended in sixty lines of googleapiclient/httplib2 traceback finishing with
"TimeoutError: [WinError 10060]". That reads like a bug in the extractor; it was their network.
"""
import unittest

from app.network_hint import explain, friendly_network_errors, network_failure


class WinTimeout(TimeoutError):
    winerror = 10060


class Recognises(unittest.TestCase):
    def test_a_windows_connection_timeout_is_recognised(self):
        self.assertEqual(network_failure(WinTimeout("no answer")), "the connection timed out (nothing answered)")

    def test_it_is_recognised_through_the_wrapping_exceptions(self):
        """The real one arrives several frames deep, raised from inside ensure_master_workbook."""
        try:
            try:
                raise WinTimeout("no answer")
            except Exception as inner:
                raise RuntimeError("ensure_master_workbook") from inner
        except Exception as exc:
            self.assertIsNotNone(network_failure(exc))

    def test_other_connection_failures_are_recognised_by_name(self):
        for exc in (ConnectionResetError("reset"), ConnectionRefusedError("refused")):
            self.assertIsNotNone(network_failure(exc), repr(exc))

    def test_a_fault_in_our_own_code_is_not_called_a_network_failure(self):
        for exc in (ValueError("bad row"), KeyError("Brand"), AttributeError("'list' object has no attribute 'get'")):
            self.assertIsNone(network_failure(exc), repr(exc))

    def test_the_explanation_names_the_hosts_and_says_nothing_was_written(self):
        said = []
        self.assertTrue(explain(WinTimeout("no answer"), say=said.append))
        text = "\n".join(said)
        self.assertIn("sheets.googleapis.com", text)
        self.assertIn("nothing was written", text)
        self.assertIn("Test-NetConnection", text)

    def test_nothing_is_printed_for_an_ordinary_error(self):
        said = []
        self.assertFalse(explain(ValueError("bad row"), say=said.append))
        self.assertEqual(said, [])


class Wrapper(unittest.TestCase):
    def test_a_network_failure_ends_the_command_quietly(self):
        said = []
        with self.assertRaises(SystemExit) as got:
            with friendly_network_errors(say=said.append):
                raise WinTimeout("no answer")
        self.assertEqual(got.exception.code, 2)                 # still a failure, still a non-zero exit
        self.assertIn("COULD NOT REACH GOOGLE", "\n".join(said))

    def test_a_real_error_is_re_raised_untouched(self):
        said = []
        with self.assertRaises(ValueError):
            with friendly_network_errors(say=said.append):
                raise ValueError("a real bug")
        self.assertEqual(said, [])

    def test_a_clean_run_passes_through(self):
        with friendly_network_errors():
            pass


if __name__ == "__main__":
    unittest.main()

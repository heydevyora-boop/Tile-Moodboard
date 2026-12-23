"""Say plainly when a run failed because Google could not be reached.

A blocked or timed-out connection to Google surfaced as sixty lines of googleapiclient/httplib2 traceback ending
in "TimeoutError: [WinError 10060]", which reads like a bug in the extractor. It is not: nothing was extracted,
nothing was written and no metadata was invented, because the pipeline could not talk to Google at all.

This module only recognises such a failure and words it. It changes no behaviour: the command still ends in an
error, with the same non-zero exit.
"""
import os
import sys
from contextlib import contextmanager
from typing import Optional

#: the hosts a run has to reach for Drive and Sheets
HOSTS = ("sheets.googleapis.com", "www.googleapis.com", "oauth2.googleapis.com", "drive.googleapis.com")

#: exception names that mean "the connection itself did not happen", whatever library raised them
_NETWORK_NAMES = frozenset({
    "TimeoutError", "ConnectionError", "ConnectionResetError", "ConnectionAbortedError", "ConnectionRefusedError",
    "ServerNotFoundError",          # httplib2: DNS did not resolve
    "TransportError",               # google.auth
    "SSLError", "SSLEOFError", "SSLCertVerificationError", "ProxyError", "NewConnectionError", "MaxRetryError",
    "socket.timeout", "timeout", "gaierror",
})

#: Windows socket errors a person actually meets here
_WINSOCK = {10060: "the connection timed out (nothing answered)",
            10061: "the connection was refused",
            10065: "the host could not be reached",
            11001: "the host name could not be resolved"}


def network_failure(exc: BaseException) -> Optional[str]:
    """One line saying what went wrong at the network level, or None when this is not a network failure."""
    seen = []
    cur: Optional[BaseException] = exc
    while cur is not None and len(seen) < 12:
        name = type(cur).__name__
        if name in _NETWORK_NAMES or (isinstance(cur, OSError) and getattr(cur, "winerror", None) in _WINSOCK):
            why = _WINSOCK.get(getattr(cur, "winerror", None) or 0) or f"{name}: {cur}".strip()
            return why[:200]
        seen.append(cur)
        cur = cur.__cause__ or cur.__context__
    return None


def explain(exc: BaseException, say=print) -> bool:
    """Print the explanation when `exc` is a network failure. True when it was one."""
    why = network_failure(exc)
    if not why:
        return False
    say("")
    say("=" * 70)
    say("COULD NOT REACH GOOGLE")
    say("=" * 70)
    say(f"  what happened : {why}")
    say(f"  needs to reach: {', '.join(HOSTS)}")
    say("")
    say("  This is not a fault in the extractor. Nothing was extracted, nothing was written to the sheet or to")
    say("  Drive, and no metadata was guessed. Run the command again once the connection works.")
    say("")
    say("  Usual causes, in the order worth checking:")
    say("    1. A VPN or proxy is on, or was just turned off and the connection is still half-set.")
    say("    2. Antivirus / firewall HTTPS filtering is blocking googleapis.com.")
    say("    3. The office or ISP network blocks Google APIs (the backend can still answer: it is a different host).")
    say("    4. Google itself is briefly unavailable -- try again in a few minutes.")
    say("")
    say("  To see which it is, in the SAME PowerShell window:")
    say("    Test-NetConnection sheets.googleapis.com -Port 443")
    say("    curl.exe -s -o NUL -w \"%{http_code}`n\" https://sheets.googleapis.com/$discovery/rest?version=v4")
    say("  TcpTestSucceeded : True, and a three-digit code, mean the connection is fine and the run can go ahead.")
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        if os.environ.get(var):
            say(f"  NOTE: {var} is set to {os.environ[var]!r} -- every Google call goes through that proxy.")
    say("=" * 70)
    return True


@contextmanager
def friendly_network_errors(say=print):
    """Wrap a command: a network failure is explained and the command ends quietly; anything else is re-raised."""
    try:
        yield
    except SystemExit:
        raise
    except BaseException as exc:            # noqa: BLE001 -- re-raised below unless it is a network failure
        if explain(exc, say=say):
            sys.exit(2)
        raise

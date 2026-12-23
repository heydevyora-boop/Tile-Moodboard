"""Gemini fallback for label crops that OCR could not read confidently.

Design constraints (approved):
  * Used ONLY when OCR confidence is low or the label is ambiguous.
  * Sends one small label crop, never the whole page and never any
    credential, Sheet/Drive/ERP identifier or file path.
  * Off unless a key is present in the environment (``GEMINI_API_KEY``,
    referenced by name only) AND the caller enables it.
  * Does NOT import ``gemini_service.py`` (that module raises at import time
    when the key is missing and is protected). It reads the same environment
    variables (``GEMINI_MODEL`` default ``gemini-3.1-flash-lite``) itself.
  * A SINGLE answer from Gemini is never auto-verified: the record keeps
    ``needs_review`` and the method is recorded as "Gemini".
  * ``read_label_many`` reads the SAME printed label from two different
    renderings of the page region (different resolution / padding). Only when
    both transcriptions agree exactly is the read strong enough to stand on its
    own (``agreed``); the caller may then treat it as a printed value. Two
    renderings are two separate looks at the paper, so an agreement is evidence
    about what is printed, not the model repeating itself: a catalogue whose
    pages carry no text layer can be read no other way.
"""

from __future__ import annotations

import io
import json
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Optional

DEFAULT_MODEL = "gemini-3.1-flash-lite"

PROMPT = """You are reading ONE small crop from a ceramic tile catalogue page.
Return strict JSON: {{"text": <string or null>, "kind": "{kind}", "legible": <true|false>}}.
Transcribe EXACTLY what is printed, keep the original spelling and capitalisation
(do not correct typos). If the text is not clearly readable, or the crop holds
only single letters/symbols, return {{"text": null, "legible": false}}.
Never invent text. Expected kind of text: {kind} ({hint})."""

KIND_HINTS = {
    "name": "a product / series name, e.g. 'OITA HASHI'",
    "size": "a tile size in mm, e.g. '150 X 250' (copy the digits exactly as printed)",
    "variant": "a colour / variant label under a tile swatch, e.g. 'FERN'",
    "thickness": "a thickness such as '8.5 MM'",
    "finish": "a finish such as 'MATT'",
}


def as_answer(parsed: object) -> Dict[str, object]:
    """One answer object out of whatever JSON came back. Never raises on a shape we did not expect.

    The model is asked for a JSON object and usually sends one. It sometimes sends a LIST of objects instead (one
    per crop it thinks it saw), and `{}.get` on a list is an AttributeError that used to abort reading a whole
    page: "names not read (AttributeError: 'list' object has no attribute 'get')". A list means the first object in
    it; anything that is not an object at all means nothing was read, which the caller already handles.
    """
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, dict):
                return item
    return {}


@dataclass
class GeminiResult:
    available: bool
    text: Optional[str] = None
    legible: bool = False
    confidence: float = 0.0
    error: Optional[str] = None
    reads: int = 0                 # how many renderings were read
    agreed: bool = False           # every rendering returned the same text


@dataclass
class GeminiStats:
    requested: int = 0
    called: int = 0
    answered: int = 0
    unavailable: int = 0
    errors: int = 0
    by_kind: Dict[str, int] = field(default_factory=dict)


def gemini_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY"))


def _default_client_factory():  # pragma: no cover - needs network + key
    from google import genai
    return genai.Client(api_key=os.getenv("GEMINI_API_KEY"))


def _same(a: Optional[str], b: Optional[str]) -> bool:
    def norm(t: Optional[str]) -> str:
        return re.sub(r"[^a-z0-9]+", "", (t or "").lower())
    return bool(norm(a)) and norm(a) == norm(b)


def read_label_many(
    images,
    kind: str,
    stats: Optional[GeminiStats] = None,
    enabled: bool = True,
    client_factory: Optional[Callable[[], object]] = None,
) -> GeminiResult:
    """Read ONE printed label from several renderings of the same page region (see the module docstring).

    ``agreed`` is True only when at least two renderings were read and every one returned the same text; the spelling kept is the
    first rendering's, exactly as it came back."""
    results = [read_label(img, kind, stats=stats, enabled=enabled, client_factory=client_factory) for img in images or []]
    if not results:
        return GeminiResult(available=False, error="no_crop")
    first = results[0]
    legible = [r for r in results if r.legible and r.text]
    agreed = len(results) >= 2 and len(legible) == len(results) and all(_same(results[0].text, r.text) for r in results[1:])
    return GeminiResult(available=any(r.available for r in results),
                        text=(legible[0].text if legible else None),
                        legible=bool(legible) and len(legible) == len(results),
                        confidence=0.92 if agreed else (0.6 if legible else 0.0),
                        error=first.error, reads=len(results), agreed=agreed)


def read_label(
    image,
    kind: str,
    stats: Optional[GeminiStats] = None,
    enabled: bool = True,
    client_factory: Optional[Callable[[], object]] = None,
) -> GeminiResult:
    """Ask Gemini to transcribe one label crop (PIL image). Safe to call when
    Gemini is not configured: returns ``available=False`` without any request."""
    stats = stats if stats is not None else GeminiStats()
    stats.requested += 1
    stats.by_kind[kind] = stats.by_kind.get(kind, 0) + 1
    if not enabled or (client_factory is None and not gemini_configured()):
        stats.unavailable += 1
        return GeminiResult(available=False, error="gemini_not_configured_or_disabled")
    try:
        from google.genai import types  # type: ignore
        client = (client_factory or _default_client_factory)()
        buf = io.BytesIO()
        image.save(buf, "PNG")
        prompt = PROMPT.format(kind=kind, hint=KIND_HINTS.get(kind, kind))
        stats.called += 1
        resp = client.models.generate_content(
            model=os.getenv("GEMINI_MODEL", DEFAULT_MODEL),
            contents=[types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png"), prompt],
            config=types.GenerateContentConfig(temperature=0, response_mime_type="application/json"),
        )
        data = as_answer(json.loads(getattr(resp, "text", "") or "{}"))
    except Exception as exc:
        stats.errors += 1
        return GeminiResult(available=True, error=f"{type(exc).__name__}")
    text = data.get("text")
    legible = bool(data.get("legible")) and bool(text)
    stats.answered += 1
    # Gemini gives no calibrated confidence. A fixed, deliberately modest value
    # keeps these records below the auto-verify threshold.
    return GeminiResult(
        available=True,
        text=re.sub(r"\s+", " ", text).strip() if legible else None,
        legible=legible,
        confidence=0.6 if legible else 0.0,
    )


# --- reading a WHOLE page of a catalogue nobody wrote a profile for -----------------------------------------------

#: What the owner marked for us on their own catalogues, turned into instructions for the model. These are the places
#: the two compulsory fields are printed in every reference catalogue we have been shown (see
#: tests/names/REFERENCE_CATALOGUES.md): a corner of the product panel, a caption under or over the tile swatch, and
#: the size along the bottom edge. It tells the model WHERE TO LOOK. It never tells it what to answer.
PAGE_PROMPT = """You are reading ONE page of a ceramic tile catalogue, as an image.

Report only what is PRINTED on this page. Never invent, translate, complete or correct anything.

Return strict JSON:
{"product_name": <string or null>, "size": <string or null>, "finish": <string or null>, "where": <string or null>}

product_name: the name of the tile shown on this page, printed as a short label. In these catalogues it is printed
  in one of these places:
    * a corner of the panel that holds the tile picture, often on two lines ("Nordic" / "Beige" = "Nordic Beige",
      "Calacatta" / "Bianco", "Rock" / "Olive");
    * a caption directly under or directly over the tile swatch;
    * a heading over a row of swatches.
  It is NOT: the brand or its logo ("Grafite ceramics", "Seron", "Morson"), the collection or series line
  ("Nordic Series", "Universal Collection"), the tile size, the finish, a page number, a web address, a phone
  number, or a badge such as "LIVE PHOTO" / "Tap Here" / "Scan Here".
  If several different tiles with different names are shown, return null.

size: the tile size printed on the page, copied digit for digit as printed, e.g. "1200x1800mm", "600 X 1200",
  "120x180cm". It is usually printed along the bottom edge of the panel, or under the swatch. Not the thickness
  ("9mm", "15 MM"), which has no second number.

finish: a finish or surface word printed next to the size, e.g. "Frost", "Matt", "Glossy", "PGVT". Null if none.

where: a few words saying where on the page you read the name, e.g. "top right corner of the right panel".

Any field you cannot read on this page must be null. A page with no tile and no label returns all nulls."""


def read_page_fields(
    images,
    stats: Optional[GeminiStats] = None,
    enabled: bool = True,
    client_factory: Optional[Callable[[], object]] = None,
) -> Dict[str, object]:
    """Read the printed product name and tile size off a WHOLE catalogue page, for a catalogue with no profile.

    Several renderings of the same page are read (as ``read_label_many`` does for a crop). A field counts as
    ``agreed`` only when every rendering returned the same text, which is evidence about what is printed rather
    than the model repeating itself. Nothing here is ever auto-verified: the caller keeps ``needs_review``.
    """
    out: Dict[str, object] = {"available": False, "product_name": None, "size": None, "finish": None,
                              "where": None, "agreed": False, "reads": 0, "error": None}
    stats = stats if stats is not None else GeminiStats()
    answers = []
    for img in images or []:
        stats.requested += 1
        stats.by_kind["page"] = stats.by_kind.get("page", 0) + 1
        if not enabled or (client_factory is None and not gemini_configured()):
            stats.unavailable += 1
            out["error"] = "gemini_not_configured_or_disabled"
            return out
        try:
            from google.genai import types  # type: ignore
            client = (client_factory or _default_client_factory)()
            buf = io.BytesIO()
            img.save(buf, "PNG")
            stats.called += 1
            resp = client.models.generate_content(
                model=os.getenv("GEMINI_MODEL", DEFAULT_MODEL),
                contents=[types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png"), PAGE_PROMPT],
                config=types.GenerateContentConfig(temperature=0, response_mime_type="application/json"),
            )
            answers.append(as_answer(json.loads(getattr(resp, "text", "") or "{}")))
            stats.answered += 1
        except Exception as exc:  # noqa: BLE001 -- reported; the page is simply left unread
            stats.errors += 1
            out.update(available=True, error=f"{type(exc).__name__}")
            return out
    if not answers:
        out["error"] = "no_page_image"
        return out
    out["available"] = True
    out["reads"] = len(answers)

    def field(key: str):
        vals = [re.sub(r"\s+", " ", str(a.get(key) or "")).strip() or None for a in answers]
        if not vals or vals[0] is None:
            return None, False
        return vals[0], len(vals) >= 2 and all(_same(vals[0], v) for v in vals[1:])

    name, name_agreed = field("product_name")
    size, _ = field("size")
    finish, _ = field("finish")
    where, _ = field("where")
    out.update(product_name=name, size=size, finish=finish, where=where, agreed=bool(name and name_agreed))
    return out

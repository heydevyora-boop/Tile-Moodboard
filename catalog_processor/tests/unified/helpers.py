"""Synthetic PDF helpers so the unified tests need no real catalogue."""
import io
import os

import numpy as np
import pymupdf
from PIL import Image


def png_bytes(seed: int, w: int = 400, h: int = 300) -> bytes:
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 255, size=(h, w, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    return buf.getvalue()


def make_pdf(path: str, pages: int = 6, dup_on_page: int = 4) -> str:
    """pages x A4-ish landscape. Page n holds two distinct images (seeds n, n+100);
    page `dup_on_page` also repeats the first image's bytes (a content duplicate)."""
    doc = pymupdf.open()
    for n in range(1, pages + 1):
        page = doc.new_page(width=842, height=595)
        page.insert_text((50, 40), f"PAGE {n} TILE NAME {n}", fontsize=18)
        page.insert_image(pymupdf.Rect(50, 80, 350, 300), stream=png_bytes(n))
        page.insert_image(pymupdf.Rect(400, 80, 700, 300), stream=png_bytes(n + 100))
        if n == dup_on_page:
            page.insert_image(pymupdf.Rect(50, 330, 350, 550), stream=png_bytes(n))
    doc.save(path)
    doc.close()
    return path

"""Sequential page selection for the unified catalogue pipeline.

The existing extractors process EVERY page of the PDF they are given and have
no page limit. To honour a page limit without editing them, the unified runner
hands them a temporary copy that contains only the selected pages, in strictly
ascending original order. Because that copy renumbers its pages, every record
the unified pipeline emits is translated back to the ORIGINAL page number via
`PageCopy.original_page`.

Never selects random pages; never skips a page inside the requested range.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List

import pymupdf

DEFAULT_MAX_PAGES = 5


class PageLimitError(RuntimeError):
    pass


@dataclass
class PageCopy:
    source_pdf: str
    copy_pdf: str
    original_total_pages: int
    original_pages: List[int]                    # ascending, consecutive
    page_map: Dict[int, int] = field(default_factory=dict)   # copy page -> original page

    def original_page(self, copy_page: int) -> int:
        return self.page_map[copy_page]

    def copy_page(self, original_page: int) -> int:
        for c, o in self.page_map.items():
            if o == original_page:
                return c
        raise KeyError(original_page)


def plan_pages(total_pages: int, first_page: int = 1, count: int = DEFAULT_MAX_PAGES,
               max_pages: int = DEFAULT_MAX_PAGES) -> List[int]:
    """Consecutive ascending original page numbers; raises on any violation."""
    if count < 1:
        raise ValueError("count must be >= 1")
    if count > max_pages:
        raise PageLimitError(f"{count} pages requested but the configured page limit is {max_pages}")
    if first_page < 1:
        raise ValueError("first_page must be >= 1 (pages are 1-based)")
    last = first_page + count - 1
    if last > total_pages:
        raise ValueError(f"pages {first_page}-{last} exceed the PDF's {total_pages} pages")
    return list(range(first_page, last + 1))


def make_page_copy(pdf_path: str, dest_dir: str, first_page: int = 1, count: int = DEFAULT_MAX_PAGES,
                   max_pages: int = DEFAULT_MAX_PAGES) -> PageCopy:
    """Write a copy of the selected pages (original order) into dest_dir.

    The copy keeps the original file name so the extractor's file naming
    (<stem>_page_<n>_image_<i>) stays recognisable. The source PDF is only read.
    """
    if os.path.exists(dest_dir) and os.listdir(dest_dir):
        raise FileExistsError(f"refusing to reuse a non-empty directory: {dest_dir}")
    src = pymupdf.open(pdf_path)
    try:
        total = len(src)
        pages = plan_pages(total, first_page, count, max_pages)
        os.makedirs(dest_dir, exist_ok=True)
        copy_path = os.path.join(dest_dir, os.path.basename(pdf_path))
        sub = pymupdf.open()
        try:
            sub.insert_pdf(src, from_page=pages[0] - 1, to_page=pages[-1] - 1)
            sub.save(copy_path)
        finally:
            sub.close()
    finally:
        src.close()
    return PageCopy(source_pdf=pdf_path, copy_pdf=copy_path, original_total_pages=total,
                    original_pages=pages, page_map={i + 1: p for i, p in enumerate(pages)})

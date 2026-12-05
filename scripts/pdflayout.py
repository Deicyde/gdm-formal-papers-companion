"""Rows of text with their fonts, read from a PDF by poppler's `pdftohtml -xml`.

`pdftotext -bbox-layout` aborts on many arXiv PDFs with poppler 26.04 (it throws
while writing the document title), so the layout comes from `pdftohtml -xml`,
which also names each run's font. A row is a set of runs that share a line of
one column; its style counts the characters set in italic, bold and math fonts,
which is how a theorem's italic body is told from the upright text after it.
"""

from __future__ import annotations

import html
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

_PAGE = re.compile(r'<page number="(\d+)"[^>]*height="([\d.]+)" width="([\d.]+)"')
_FONT = re.compile(r'<fontspec id="(\d+)" size="([\d.-]+)" family="([^"]*)"')
_TEXT = re.compile(r'<text top="([\d.-]+)" left="([\d.-]+)" width="([\d.-]+)" height="([\d.-]+)" font="(\d+)"[^>]*>(.*?)</text>', re.S)
_TAG = re.compile(r"<[^>]+>")

_MATH = re.compile(r"CMMI|CMSY|CMEX|CMBSY|MSBM|MSAM|EUFM|EUSM|EUEX|RSFS|Math|Symbol|MTMI|MTSY|MTEX|rtxm|rtxs|txsy|txex|"
                   r"pxsy|pxex|esint|wasy|stmary|dsrom|bbm|bbold|MnSymbol|StandardSymbol|CMMIB|LMMathItalic|"
                   r"LMMathSymbols|LMMathExtension|STIXGeneral-Italic|STIXMath|XITSMath|NewCM.*Math", re.I)
_ITALIC = re.compile(r"CMTI|CMSL|CMBXTI|CMBXSL|Italic|Ital|Oblique|-It\b|-It[A-Z]|-BoldIt|\bTI\d|SFTI|SFSL|SFBI|"
                     r"LMRoman\d+-Italic|ReguItal|MediItal|BoldItal|-Slanted|Slant", re.I)
_BOLD = re.compile(r"CMBX|CMB\d|Bold|-Bd|Semibold|SemiBold|Black|Heavy|SFBX|SFBI|-Medi|Demi", re.I)
_CAPS = re.compile(r"CMCSC|SFCC|CSC\d|SmallCap|-SC\b|Caps", re.I)


@dataclass
class Run:
    page: int
    top: float
    left: float
    width: float
    height: float
    text: str
    style: str        # "math", "italic", "bold", "caps", "roman"

    @property
    def bottom(self) -> float:
        return self.top + self.height

    @property
    def right(self) -> float:
        return self.left + self.width


@dataclass
class Row:
    page: int
    column: int
    runs: list[Run] = field(default_factory=list)

    @property
    def top(self) -> float:
        return min(r.top for r in self.runs)

    @property
    def bottom(self) -> float:
        return max(r.bottom for r in self.runs)

    @property
    def left(self) -> float:
        return min(r.left for r in self.runs)

    @property
    def right(self) -> float:
        return max(r.right for r in self.runs)

    @property
    def text(self) -> str:
        out, prev = [], None
        for run in sorted(self.runs, key=lambda r: r.left):
            if prev is not None and run.left - prev.right > 0.15 * max(run.height, 1):
                out.append(" ")
            out.append(run.text)
            prev = run
        return re.sub(r"\s+", " ", "".join(out)).strip()

    def chars(self, style: str) -> int:
        return sum(len(r.text.strip()) for r in self.runs if r.style == style)

    def letters(self) -> int:
        """Characters of words outside mathematics."""
        return sum(len(re.sub(r"[^A-Za-z]", "", r.text)) for r in self.runs if r.style != "math")

    def italic_share(self) -> float | None:
        """Share of the row's non-mathematical letters set in italic, or None when it has almost none."""
        total = self.letters()
        if total < 4:
            return None
        italic = sum(len(re.sub(r"[^A-Za-z]", "", r.text)) for r in self.runs if r.style == "italic")
        return italic / total


@dataclass
class Page:
    number: int
    width: float
    height: float
    columns: int
    rows: list[Row]


def classify(family: str) -> str:
    name = family.split("+", 1)[-1]
    if _MATH.search(name):
        return "math"
    if _ITALIC.search(name):
        return "italic"
    if _CAPS.search(name):
        return "caps"
    if _BOLD.search(name):
        return "bold"
    return "roman"


def read_runs(pdf: Path) -> tuple[list[Run], dict[int, tuple[float, float]]]:
    out = subprocess.run(["pdftohtml", "-xml", "-i", "-stdout", "-q", "-nodrm", str(pdf)],
                         capture_output=True, check=True).stdout.decode("utf-8", "replace")
    fonts: dict[str, str] = {}
    pages: dict[int, tuple[float, float]] = {}
    runs: list[Run] = []
    pieces = re.split(r"(?=<page number=)", out)
    for piece in pieces:
        m = _PAGE.search(piece)
        if not m:
            continue
        number = int(m.group(1))
        pages[number] = (float(m.group(3)), float(m.group(2)))
        for f in _FONT.finditer(piece):
            fonts[f.group(1)] = f.group(3)
        for t in _TEXT.finditer(piece):
            raw = t.group(6)
            text = html.unescape(_TAG.sub("", raw))
            if not text.strip():
                continue
            style = classify(fonts.get(t.group(5), ""))
            if style == "roman":
                # pdftohtml marks bold and italic by the font's own flags when its name does not say so.
                flagged = "".join(m.group(2) for m in re.finditer(r"<([bi])>(.*?)</\1>", raw, re.S))
                if len(html.unescape(_TAG.sub("", flagged)).strip()) >= 0.8 * len(text.strip()):
                    style = "bold" if re.match(r"\s*(?:<i>)?<b>", raw) else "italic"
            runs.append(Run(number, float(t.group(1)), float(t.group(2)), float(t.group(3)),
                            float(t.group(4)), text, style))
    return runs, pages


def _column_vote(runs: list[Run], width: float, height: float) -> int | None:
    """2 or 1 when the page's prose says so, None when it has too little prose to tell."""
    body = [r for r in runs if height * 0.1 < r.top < height * 0.94 and r.style != "math"
            and len(re.sub(r"[^A-Za-z]", "", r.text)) >= 12]
    if len(body) < 12:
        return None
    mid = width / 2
    crossing = sum(1 for r in body if r.left < mid - 4 and r.right > mid + 4)
    left = sum(1 for r in body if r.right <= mid + 4)
    right = sum(1 for r in body if r.left >= mid - 4)
    if crossing <= 0.03 * len(body) and left > 0.25 * len(body) and right > 0.25 * len(body):
        return 2
    if crossing > 0.12 * len(body):
        return 1
    return None


def _full_width_band(runs: list[Run], width: float, height: float) -> float | None:
    """Where a page's full-width top ends, when below it the prose is set in two columns; else None.

    Full-width lines in the bottom 15% (footnotes) are left out of both the band and the vote.
    """
    mid = width / 2
    def crosses(r: Run) -> bool:
        return (r.left < mid - 4 and r.right > mid + 4 and r.style != "math"
                and len(re.sub(r"[^A-Za-z]", "", r.text)) >= 12)
    upper = [r for r in runs if crosses(r) and r.top < height * 0.85]
    if not upper:
        return None
    band = max(r.bottom for r in upper)
    if band > height * 0.8:
        return None
    below = [r for r in runs if r.top > band and r.top < height * 0.85]
    return band + 1 if _column_vote(below, width, height) == 2 else None


def _rows(runs: list[Run], page: int, column: int) -> list[Row]:
    rows: list[Row] = []
    for run in sorted(runs, key=lambda r: (r.top, r.left)):
        placed = False
        for row in rows[-4:]:
            top, bottom = row.top, row.bottom
            overlap = min(bottom, run.bottom) - max(top, run.top)
            if overlap > 0.45 * min(run.height, bottom - top):
                row.runs.append(run)
                placed = True
                break
        if not placed:
            rows.append(Row(page, column, [run]))
    rows.sort(key=lambda r: r.top)
    return rows


def layout(pdf: Path) -> list[Page]:
    runs, sizes = read_runs(pdf)
    by_page: dict[int, list[Run]] = {}
    for run in runs:
        by_page.setdefault(run.page, []).append(run)
    votes = {n: _column_vote(by_page.get(n, []), *sizes[n]) for n in sizes}
    twos = sum(1 for v in votes.values() if v == 2)
    ones = sum(1 for v in votes.values() if v == 1)
    default = 2 if twos > ones else 1
    pages = []
    for number in sorted(sizes):
        width, height = sizes[number]
        here = by_page.get(number, [])
        cols = votes[number] or default
        if cols == 2 and not any(r.right <= width / 2 + 4 for r in here):
            cols = 1
        band = _full_width_band(here, width, height) if default == 2 and cols == 1 else None
        if band is not None:
            # A first page: title and abstract across the page, then two columns. The band's rows are column 2.
            mid = width / 2
            top = [r for r in here if r.top < band]
            rest = [r for r in here if r.top >= band]
            rows = (_rows(top, number, 2) + _rows([r for r in rest if (r.left + r.right) / 2 < mid], number, 0)
                    + _rows([r for r in rest if (r.left + r.right) / 2 >= mid], number, 1))
            pages.append(Page(number, width, height, 2, rows))
            continue
        if cols == 2:
            mid = width / 2
            rows = (_rows([r for r in here if (r.left + r.right) / 2 < mid], number, 0)
                    + _rows([r for r in here if (r.left + r.right) / 2 >= mid], number, 1))
        else:
            rows = _rows(here, number, 0)
        pages.append(Page(number, width, height, cols, rows))
    return pages

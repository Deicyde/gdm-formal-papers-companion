"""Boxes on the PDF for numbered items, found by what the page prints.

A theorem-like item starts at the row that opens with its label (`Theorem 3.3.`,
`Lemma A.1 (Name).`, or `3.3 Theorem.`) and runs until the text changes: in an
italic (plain-style) environment, the first upright row; otherwise a new
paragraph, a `Proof`, the next label or a section heading. An equation is the
row that ends with its number; a section, its heading row. An item whose label
the text layer does not show is left unplaced, never guessed.
"""

from __future__ import annotations

import difflib
import re
import statistics
from dataclasses import dataclass

import tags
from pdflayout import Page, Row

_KIND_ALT = "|".join(sorted({k for k, v in tags.KINDS.items() if v}, key=len, reverse=True))
_HEAD = re.compile(rf"^(?:(?P<prefix>Main|Key|Technical|Auxiliary)\s+)?(?P<kind>(?i:{_KIND_ALT}))\.?\s*(?P<num>{tags.NUM})(?P<rest>.*)$")
_SWAP = re.compile(rf"^(?P<num>{tags.NUM})\.?\s+(?P<kind>(?i:{_KIND_ALT}))\b\.?(?P<rest>.*)$")
_PROOF = re.compile(r"^(?:Proof|Sketch of proof|Proof sketch|Proof of)\b", re.I)
_SECTION = re.compile(r"^(?P<num>(?:\d+|[A-Z])(?:\.\d+)*)\.?\s+(?P<title>[A-Z][^\s]*.*)$")
_APPENDIX = re.compile(r"^(?:Appendix|APPENDIX)\s+(?P<num>[A-Z](?:\.\d+)*)\b")
_ROMAN_SECTION = re.compile(r"^(?P<roman>[IVX]{1,5})\.?\s+(?P<title>[A-Z].*)$")
_PARAGRAPH_SIGN = re.compile(r"^§\.?\s*(?P<num>\d+(?:\.\d+)*)\.?$")
_EQNUM = re.compile(r"^\((?P<num>[A-Z]?\d+(?:\.\d+)*[a-z]?)\)$")


@dataclass
class Box:
    page: int
    rect: list[float]       # [x, y, w, h] as fractions of the page, from its top left


@dataclass
class Placement:
    boxes: list[Box]
    printed: str            # the label as the page prints it
    method: str


def _norm_num(num: str) -> str:
    return num.replace("′", "'")


def heading(row: Row) -> tuple[str, str, int, str] | None:
    """`(kind, number, strength, prefix)` when a row opens a numbered environment; strength 2 for a bold or small-caps
    label, prefix the `Key` or `Main` before it, if any."""
    text = row.text
    for rx in (_HEAD, _SWAP):
        m = rx.match(text)
        if not m:
            continue
        kind = tags.KINDS.get(m.group("kind").lower())
        if not kind:
            continue
        rest = m.group("rest")
        first = sorted(row.runs, key=lambda r: r.left)[0]
        styled = first.style in ("bold", "caps") or m.group("kind").isupper() and len(m.group("kind")) > 3
        delimited = rest == "" or re.match(r"^\s*[.:(\[—–]", rest) is not None
        if not (delimited or styled and re.match(r"^\s+[A-Z0-9(]", rest)):
            continue
        if not delimited and not styled:
            continue
        prefix = (m.groupdict().get("prefix") or "").lower()
        return kind, _norm_num(m.group("num")), 2 if styled else 1, prefix
    return None


def _words(rows: list[Row], n: int = 60) -> list[str]:
    return re.findall(r"[a-z]+", " ".join(r.text for r in rows).lower())[:n]


def _is_section(row: Row, body_height: float) -> str | None:
    text = row.text
    # A display is not a heading: no equation number, little mathematics.
    if re.search(r"\(\d+(?:\.\d+)*[a-z]?\)$", text) or row.chars("math") > 0.2 * max(len(text.replace(" ", "")), 1):
        return None
    m = _APPENDIX.match(text) or _PARAGRAPH_SIGN.match(text)
    if m:
        return m.group("num")
    m = _ROMAN_SECTION.match(text)
    if m and len(text) <= 90 and len(text.split()) <= 12:
        # IEEE numbers sections I, II, …; GDM writes them as Section 1, 2, …. Only a heading set in capitals counts.
        letters = re.sub(r"[^A-Za-z]", "", m.group("title"))
        if len(letters) >= 4 and sum(c.isupper() for c in letters) >= 0.8 * len(letters):
            value = tags.roman(m.group("roman"))
            if value:
                return str(value)
    m = _SECTION.match(text)
    if not m or len(text) > 90 or len(text.split()) > 12:
        return None
    lead_runs = sorted(row.runs, key=lambda r: r.left)[:2]
    tall = max(r.height for r in row.runs) > 1.12 * body_height
    if max(r.height for r in row.runs) < 0.8 * body_height:
        return None
    letters = re.sub(r"[^A-Za-z]", "", m.group("title"))
    capitals = len(letters) >= 4 and sum(c.isupper() for c in letters) >= 0.8 * len(letters)
    styled = any(r.style in ("bold", "caps") and r.height >= 0.7 * body_height
                 and len(re.sub(r"[^A-Za-z]", "", r.text)) >= 3 for r in lead_runs)
    if styled or tall or capitals:
        if re.fullmatch(r"\d+(?:\.\d+)*", m.group("num")) and float(m.group("num").split(".")[0]) > 40:
            return None
        return m.group("num")
    return None


class Document:
    def __init__(self, pages: list[Page]):
        self.pages = {p.number: p for p in pages}
        heights = [r.height for p in pages for row in p.rows for r in row.runs if r.style != "math" and len(r.text) > 8]
        self.body_height = statistics.median(heights) if heights else 10.0
        # Running heads and feet: text at a page's top or bottom edge that recurs on other pages.
        seen: dict[str, set[int]] = {}
        for page in pages:
            for row in page.rows:
                if self._edge(page, row):
                    seen.setdefault(self._shape(row.text), set()).add(page.number)
        self.recurring = {t for t, on in seen.items() if len(on) >= 2 and t}
        self.rows: list[Row] = []
        for page in pages:
            for row in sorted(page.rows, key=lambda r: (r.column != 2, r.column)):
                if self._furniture(page, row):
                    continue
                self.rows.append(row)
        self.blocks = {}
        for page in pages:
            for col in sorted({r.column for r in page.rows}):
                here = [r for r in page.rows if r.column == col and len(r.text) > 30 and not self._furniture(page, r)]
                if len(here) >= 3:
                    lefts = sorted(r.left for r in here)
                    rights = sorted(r.right for r in here)
                    self.blocks[(page.number, col)] = (lefts[len(lefts) // 10], rights[-1 - len(rights) // 10])
        gaps = [b.top - a.bottom for a, b in zip(self.rows, self.rows[1:])
                if a.page == b.page and a.column == b.column and 0 <= b.top - a.bottom < 3 * self.body_height]
        self.gap = statistics.median(gaps) if gaps else self.body_height * 0.4
        self.headings = [(i, h) for i, row in enumerate(self.rows) if (h := heading(row))]

    @staticmethod
    def _shape(text: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[\d.]+", "", text.lower())).strip()

    @staticmethod
    def _edge(page: Page, row: Row) -> bool:
        return (row.top < page.height * 0.07 or row.bottom > page.height * 0.935) and len(row.text) < 80

    def _furniture(self, page: Page, row: Row) -> bool:
        if not self._edge(page, row):
            return False
        text = row.text
        return (self._shape(text) in self.recurring or re.fullmatch(r"[\divxlcIVXLC\s.,:/–—-]*", text) is not None
                or "arXiv:" in text or re.match(r"(?i)page\s+\d", text) is not None)

    def _block(self, row: Row) -> tuple[float, float]:
        return self.blocks.get((row.page, row.column), (row.left, row.right))

    # -- extents -------------------------------------------------------------------------

    def _environment(self, start: int) -> list[Row]:
        rows = [self.rows[start]]
        head = self.rows[start]
        m = _HEAD.match(head.text) or _SWAP.match(head.text)
        rest_italic = None
        if m:
            rest_runs = [r for r in head.runs if r.style == "italic"]
            rest_italic = bool(rest_runs) and head.italic_share() is not None and head.italic_share() > 0.3
        nxt = self.rows[start + 1] if start + 1 < len(self.rows) else None
        plain = bool(rest_italic) or (nxt is not None and (nxt.italic_share() or 0) > 0.6)
        # An algorithm's steps are indented lines; only a gap or the next heading ends it.
        algorithm = (heading(head) or ("",))[0] == "Algorithm"
        limit = 45 if plain else 22
        for i in range(start + 1, min(len(self.rows), start + limit)):
            row, prev = self.rows[i], self.rows[i - 1]
            if row.page > head.page + 1:
                break
            text = row.text
            if heading(row) or _PROOF.match(text) or _is_section(row, self.body_height):
                break
            share = row.italic_share()
            if plain:
                if share is not None and share < 0.35:
                    break
            else:
                same_col = row.page == prev.page and row.column == prev.column
                gap = row.top - prev.bottom if same_col else 0
                lo, hi = self._block(row)
                width = hi - lo
                indented = row.left - lo > 0.025 * width
                prev_short = prev.right < hi - 0.08 * width
                first = sorted(row.runs, key=lambda r: r.left)[0]
                if same_col and gap > 2.6 * max(self.gap, 1):
                    break
                if not algorithm and indented and prev_short and first.style != "math" and re.match(r"[A-Z]", text):
                    break
            rows.append(row)
        # A trailing row that is only mathematics belongs to the item; a trailing blank-ish row does not.
        while len(rows) > 1 and not rows[-1].text.strip():
            rows.pop()
        return rows

    def _boxes(self, rows: list[Row], full_width: bool = True) -> list[Box]:
        groups: dict[tuple[int, int], list[Row]] = {}
        for row in rows:
            groups.setdefault((row.page, row.column), []).append(row)
        out = []
        for (page_no, _col), group in groups.items():
            page = self.pages[page_no]
            lo, hi = self._block(group[0]) if full_width else (min(r.left for r in group), max(r.right for r in group))
            x0 = min(lo, min(r.left for r in group)) - 3
            x1 = max(hi, max(r.right for r in group)) + 3
            y0 = min(r.top for r in group) - 2
            y1 = max(r.bottom for r in group) + 2
            x0, y0 = max(x0, 0), max(y0, 0)
            x1, y1 = min(x1, page.width), min(y1, page.height)
            out.append(Box(page_no, [round(x0 / page.width, 5), round(y0 / page.height, 5),
                                     round((x1 - x0) / page.width, 5), round((y1 - y0) / page.height, 5)]))
        return out

    # -- finders -------------------------------------------------------------------------

    def theorem_like(self, kind: str, num: str, prefix: str | None = None) -> Placement | None:
        # Only a heading with the same kind and number. A heading with the same number under another
        # kind is usually a different item in another version's numbering (GDM's "Corollary 1.2" of
        # the journal version is not arXiv v1's "Theorem 1.2"), so it is left unplaced. A `prefix` (`key` for
        # `Key Proposition 2`) asks for the heading printed with it.
        num = _norm_num(num)
        exact = [(i, h) for i, h in self.headings if h[0] == kind and h[1] == num and prefix in (None, h[3])]
        method = "label"
        if not exact:
            return None
        best = max(h[2] for _, h in exact)
        chosen = [(i, h) for i, h in exact if h[2] == best]
        envs = [self._environment(i) for i, _h in chosen]
        if len(chosen) > 1:
            # Two headings with this label are boxed together only when they state the same thing (a theorem
            # restated in the introduction). Different statements, or `Key Proposition 2` beside a plain
            # `Proposition 2`, are different items, and which one GDM means is unknown: leave it unplaced.
            first = _words(envs[0])
            same = all(difflib.SequenceMatcher(None, first, _words(env)).ratio() >= 0.6 for env in envs[1:])
            if len({h[3] for _i, h in chosen}) > 1 or not same:
                return None
            chosen, envs = chosen[:2], envs[:2]
        boxes, printed = [], None
        for (i, h), env in zip(chosen, envs):
            boxes.extend(self._boxes(env))
            printed = printed or (f"{h[3].capitalize()} " if prefix and h[3] else "") + tags.label(h[0], h[1])
        return Placement(boxes, printed or tags.label(kind, num), method)

    def equation(self, num: str) -> Placement | None:
        hits, tag = [], f"({num})"
        for i, row in enumerate(self.rows):
            runs = sorted(row.runs, key=lambda r: r.left)
            lo, hi = self._block(row)
            width = max(hi - lo, 1)
            last = runs[-1].text.strip()
            # Right-hand number: the row's last run is the tag, near the column's right edge, set apart from
            # what precedes it by more than a word space (prose ending in "(3)" has a word space only).
            if last == tag and runs[-1].right > lo + 0.85 * width:
                gap = runs[-1].left - runs[-2].right if len(runs) > 1 else width
                if gap > 0.5 * self.body_height:
                    hits.append((i, runs[-1]))
                    continue
            # Left-hand number (leqno): the row opens with the tag and the rest is mostly mathematics.
            if row.text.startswith(tag + " ") and runs[0].left < lo + 0.12 * width:
                math = sum(len(r.text) for r in runs if r.style == "math")
                if math >= 0.25 * max(len(row.text) - len(tag), 1) and row.letters() < 40:
                    hits.append((i, runs[0]))
        if not hits:
            return None
        i, run = hits[0]
        row = self.rows[i]
        rows = [row]
        # A display set over several rows, numbered on its last: take the rows above it that are mathematics.
        j = i - 1
        while j >= 0 and len(rows) < 6:
            above = self.rows[j]
            if above.page != row.page or above.column != row.column or row.top - above.bottom > 3 * self.body_height:
                break
            if above.letters() > 12 or any(_EQNUM.match(r.text.strip()) for r in above.runs):
                break
            # The last line of a paragraph starts at the column's left edge; a display line is set in from it
            # or is mostly mathematics.
            lo, hi = self._block(above)
            math = sum(len(r.text.strip()) for r in above.runs if r.style == "math")
            if above.left < lo + 0.04 * (hi - lo) and math < 0.5 * max(len(above.text.replace(" ", "")), 1):
                break
            rows.insert(0, above)
            j -= 1
        return Placement(self._boxes(rows), f"({num})", "equation number")

    def section(self, num: str) -> Placement | None:
        m = re.fullmatch(r"(\d+)\.([A-Z])", num)
        if m:
            return self._lettered_subsection(m.group(1), m.group(2))
        lettered = re.fullmatch(r"[A-Z](?:\.\d+)*", num) is not None
        roman_doc = any(_ROMAN_SECTION.match(r.text) and _is_section(r, self.body_height) for r in self.rows)
        contents = self._contents_rows()
        after_appendix = False
        for i, row in enumerate(self.rows):
            if re.match(r"^(?:[IVX]+\.?\s+)?(?:APPENDIX|Appendix|APPENDICES|Appendices)\b", row.text):
                after_appendix = True
            if i in contents:
                continue
            if _is_section(row, self.body_height) == num:
                # In a document numbered I, II, …, `A.` heads a subsection; only after APPENDIX is it Appendix A.
                if lettered and roman_doc and not after_appendix and not _APPENDIX.match(row.text):
                    continue
                return Placement(self._boxes([row]), tags.label(tags.SECTION, num), "section heading")
        return None

    def _contents_rows(self) -> set[int]:
        """Rows of a table of contents: `8 Title 19`, with or without dot leaders. A row with dot leaders is one;
        otherwise a numbered row ending in a page number is one when its page has at least three such rows."""
        cached = getattr(self, "_contents", None)
        if cached is not None:
            return cached
        entry = re.compile(r"^(?:(?:Appendix|APPENDIX)\s+)?(?:\d+|[A-Z]|[IVX]+)(?:\.\d+)*\.?\s+\S.*\s(?:\.\s?)*\d{1,4}$")
        by_page: dict[int, list[int]] = {}
        out: set[int] = set()
        self._contents = out
        for i, row in enumerate(self.rows):
            if re.search(r"(?:\.\s?){4,}\s*\d{1,4}$", row.text):
                out.add(i)
            if entry.match(row.text):
                by_page.setdefault(row.page, []).append(i)
        for rows in by_page.values():
            if len(rows) >= 3:
                out.update(rows)
        return out

    def _lettered_subsection(self, section: str, letter: str) -> Placement | None:
        """IEEE's `B. Title` under the section headed `IV.`: what `Section IV.B` names."""
        inside = False
        for row in self.rows:
            m = re.match(r"^([A-Z])\.\s+[A-Z]", row.text)
            first = sorted(row.runs, key=lambda r: r.left)[0]
            if m and len(row.text) <= 90 and first.style in ("italic", "bold", "caps"):
                if inside and m.group(1) == letter:
                    return Placement(self._boxes([row]), f"{letter}.", "subsection heading")
                continue
            if _ROMAN_SECTION.match(row.text) and _is_section(row, self.body_height) is not None:
                inside = _is_section(row, self.body_height) == section
        return None

    def place(self, kind: str, num: str, prefix: str | None = None) -> Placement | None:
        if kind == tags.EQUATION:
            return self.equation(num)
        if kind == tags.SECTION:
            return self.section(num)
        return self.theorem_like(kind, num, prefix)

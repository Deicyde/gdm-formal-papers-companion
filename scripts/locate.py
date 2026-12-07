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
_OTHER = re.compile(r"(?:(?:Figure|Fig\.|FIGURE|Table|TABLE)\s*(?:[A-Z]\.?)?\d+(?:\.\d+)*\s*[.:]|(?:Notations?|Conventions?|"
                    r"Setting|Question|Exercise|Fact|Observation|Hypothesis|Terminology|Summary)\s+(?:[A-Z]\.?)?\d+(?:\.\d+)*\.\s)")
_EQTAIL = re.compile(r"\s*\([A-Z]?\d+(?:\.\d+)*[a-z]?\)\s*$")
_ABBREV = re.compile(r"(?i)\b(?:i\.e|e\.g|cf|viz|resp|vs)\.$")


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
        # Running heads and feet: text at a page's top or bottom edge that recurs on other pages. A page's first and
        # last rows count as its edges wherever they sit, since margins differ between papers (a running head can sit
        # at 17% of the page height, a page number at 90%).
        self.ends = set()
        for page in pages:
            if page.rows:
                self.ends.add(id(min(page.rows, key=lambda r: r.top)))
                self.ends.add(id(max(page.rows, key=lambda r: r.bottom)))
        seen: dict[str, set[int]] = {}
        for page in pages:
            for row in page.rows:
                if self._edge(page, row):
                    seen.setdefault(self._shape(row.text), set()).add(page.number)
        self.recurring = {t for t, on in seen.items() if len(on) >= 2 and t}
        self.rows: list[Row] = []
        measured: list[Row] = []
        for page in pages:
            for row in sorted(page.rows, key=lambda r: (r.column != 2, r.column)):
                if not self._furniture(page, row):
                    self.rows.append(row)
                elif self._band(page, row):
                    continue
                measured.append(row)
        self.blocks = {}
        for page in pages:
            for col in sorted({r.column for r in page.rows}):
                here = [r for r in page.rows if r.column == col and len(r.text) > 30 and not self._furniture(page, r)]
                if len(here) >= 3:
                    lefts = sorted(r.left for r in here)
                    rights = sorted(r.right for r in here)
                    self.blocks[(page.number, col)] = (lefts[len(lefts) // 10], rights[-1 - len(rights) // 10])
        # The line gap is measured with only the bands' furniture set aside, so that setting aside a page number
        # further in does not move the thresholds the statement finder takes from it.
        gaps = [b.top - a.bottom for a, b in zip(measured, measured[1:])
                if a.page == b.page and a.column == b.column and 0 <= b.top - a.bottom < 3 * self.body_height]
        self.gap = statistics.median(gaps) if gaps else self.body_height * 0.4
        self.headings = [(i, h) for i, row in enumerate(self.rows) if (h := heading(row))]

    @staticmethod
    def _shape(text: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[\d.]+", "", text.lower())).strip()

    @staticmethod
    def _band(page: Page, row: Row) -> bool:
        return row.top < page.height * 0.07 or row.bottom > page.height * 0.935

    def _edge(self, page: Page, row: Row) -> bool:
        return (self._band(page, row) or id(row) in self.ends) and len(row.text) < 80

    def _furniture(self, page: Page, row: Row) -> bool:
        if not self._edge(page, row):
            return False
        text = row.text
        # Outside the fixed band a recurring text must be long enough not to be a word like "where".
        shape = self._shape(text)
        return (shape in self.recurring and (self._band(page, row) or len(shape) >= 6) or re.fullmatch(r"[\divxlcIVXLC\s.,:/–—-]*", text) is not None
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
        in_display = False
        for i in range(start + 1, min(len(self.rows), start + limit)):
            row, prev = self.rows[i], self.rows[i - 1]
            if row.page > head.page + 1:
                break
            text = row.text
            if heading(row) or _PROOF.match(text) or _is_section(row, self.body_height) or _OTHER.match(text):
                break
            share = row.italic_share()
            lo, hi = self._block(row)
            width = hi - lo
            # A display: a row of mathematics with few words, set in from the margin or mostly mathematics. It belongs to
            # the statement when the line before it stops mid-sentence ("... one has", "In the case where").
            math = sum(len(r.text.strip()) for r in row.runs if r.style == "math")
            display = row.letters() <= 12 and (row.left - lo > 0.05 * width
                                               or math >= 0.5 * max(len(text.replace(" ", "")), 1))
            before = _EQTAIL.sub("", prev.text).rstrip()
            mid_sentence = bool(before) and not before.endswith((".", "?", "!"))
            if plain:
                # The last line of a statement can be mostly mathematics and upright words ("as h(q) = constant.");
                # it still belongs to the statement when the line before it stops mid-sentence.
                tail = (prev.letters() >= 20 and not re.search(r"[.:;]\s*$", prev.text) and row.letters() <= 20
                        and re.search(r"\.\s*$", text) is not None)
                if share is not None and share < 0.35 and not tail and not (display and mid_sentence):
                    break
            else:
                same_col = row.page == prev.page and row.column == prev.column
                gap = row.top - prev.bottom if same_col else 0
                indented = row.left - lo > 0.025 * width
                prev_short = prev.right < hi - 0.08 * width
                first = sorted(row.runs, key=lambda r: r.left)[0]
                # Space before a row ends the statement, unless the row is a display its last line leads into, or
                # the sentence goes on in lower case under such a display.
                if same_col and gap > 2.6 * max(self.gap, 1) and not (
                        mid_sentence and (display or (in_display and re.match(r"[a-z]", text)))):
                    break
                if not algorithm and indented and prev_short and first.style != "math" and re.match(r"[A-Z]", text):
                    break
            in_display = display
            rows.append(row)
        else:
            i = None
        stop = self.rows[i] if i is not None else None
        # A trailing row that is only mathematics belongs to the item; a trailing blank-ish row does not.
        while len(rows) > 1 and not rows[-1].text.strip():
            rows.pop()
        # Rows with few words after the statement's last line of text, when that line ends a sentence, belong to what
        # stopped the statement: they are a figure's labels above its caption, or the limits and accents of a proof's
        # first line reaching down into it. In an italic statement the last line of text is its last italic line.
        k = len(rows)
        while k > 1 and ((rows[k - 1].italic_share() or 0) < 0.35 if plain else rows[k - 1].letters() < 12):
            k -= 1
        end = _EQTAIL.sub("", rows[k - 1].text).rstrip()
        if (stop is not None and k < len(rows) and end.endswith((".", "?", "!")) and not _ABBREV.search(end)
                and (_OTHER.match(stop.text) or (heading(stop) or _PROOF.match(stop.text))
                     and rows[-1].page == stop.page and rows[-1].bottom > stop.top)):
            rows = rows[:k]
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

    def _beside(self, i: int, step: int) -> tuple[list[Row], Row | None]:
        """The rows of mathematics next to row i, nearest first, going up (step -1) or down (step 1), and the row that
        ended them when it is a line of text or another display's number row (None at a gap, page or column)."""
        row = self.rows[i]
        far = (3 if step < 0 else 0.5) * self.body_height
        out, j = [], i + step
        while 0 <= j < len(self.rows) and len(out) < 40:
            r, near = self.rows[j], (out[-1] if out else row)
            gap = near.top - r.bottom if step < 0 else r.top - near.bottom
            if r.page != row.page or r.column != row.column or gap > far:
                return out, None
            lo, hi = self._block(r)
            math = sum(len(x.text.strip()) for x in r.runs if x.style == "math")
            # The last line of a paragraph starts at the column's left edge and has words; a display line is set in
            # from it, or is mostly mathematics, or has no words outside it.
            if (r.letters() > 12 or any(_EQNUM.match(x.text.strip()) for x in r.runs)
                    or r.left < lo + 0.04 * (hi - lo) and r.letters() >= 2
                    and math < 0.5 * max(len(r.text.replace(" ", "")), 1)):
                return out, r
            out.append(r)
            j += step
        return out, None

    def _keep(self, anchor: Row, run: list[Row], stop: Row | None, up: bool) -> int:
        """How many rows of `run` (from `_beside`) belong to the display numbered on `anchor`, when the row that ended
        them touches them: they then lie between two things. Under a number, with the next display's number row
        below, they are cut at their widest gap (the nearest of near ties): a number is set on the last line of its
        display or level with its middle, so what lies between two numbers is mostly the lower display's. Against a
        line of text below, or the number row of the display above, the rows at the far end that sit closer to that
        row than to their neighbour are given back; under a line of text, only such rows that start at the column's
        edge and have words, the end of the sentence that leads into the display (a tall sign reaches up into that
        line, and a diagram's labels have words). Against a short line stopped by the margin rule all are kept."""
        if not run or stop is None:
            return len(run)
        chain = [anchor, *run, stop]
        gaps = [a.top - b.bottom if up else b.top - a.bottom for a, b in zip(chain, chain[1:])]
        if gaps[-1] > 0.5 * self.body_height:
            return len(run)
        prose = stop.letters() > 12
        number = not prose and any(_EQNUM.match(x.text.strip()) for x in stop.runs)
        if number and not up:
            widest = [k for k, g in enumerate(gaps) if g >= max(gaps) - 1]
            return widest[0]
        if not (number or prose):
            return len(run)
        def lead(r: Row) -> bool:
            lo, hi = self._block(r)
            return r.letters() >= 2 and r.left < lo + 0.1 * (hi - lo)

        n = len(run)
        while n and gaps[n] < gaps[n - 1] and (number or not up or lead(run[n - 1])):
            n -= 1
        return n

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
        # A display set over several rows, numbered on its last: take the rows above it that are mathematics.
        above, stop = self._beside(i, -1)
        above = above[:self._keep(row, above, stop, up=True)]
        n = 0
        while n < min(len(above), 5) and row.top - above[n].bottom <= 3 * self.body_height:
            n += 1
        above = above[:n]
        # A number set level with the middle of a display (a matrix, cases): take the rows of mathematics set close
        # under it too. A number alone on its row under a formula reaching its column was pushed there by the
        # formula's length, and the display ends with it.
        below = []
        alone = not any(r is not run and r.text.strip() for r in row.runs)
        if not (alone and any(r.right >= run.left - self.body_height for r in above)):
            below, stop = self._beside(i, 1)
            below = below[:self._keep(row, below, stop, up=False)][:9 - len(above)]
        rows = [*reversed(above), row, *below]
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

    def passage_span(self, page: int, first: str, last: str) -> tuple[int, int] | None:
        """Indices into `rows` of a passage of `page`: from the first row whose text contains `first` to the next row
        that contains `last` (at most 30 rows), or None."""
        squash = lambda t: re.sub(r"\s+", " ", t).strip()  # noqa: E731
        first, last = squash(first), squash(last)
        here = [i for i, r in enumerate(self.rows) if r.page == page]
        start = next((k for k, i in enumerate(here) if first and first in squash(self.rows[i].text)), None)
        if start is None:
            return None
        end = next((k for k in range(start, len(here)) if last and last in squash(self.rows[here[k]].text)), None)
        if end is None or end - start > 30:
            return None
        return here[start], here[end]

    def span(self, start: int, end: int) -> Placement:
        """A box over `rows[start..end]`, as `passage_span` gives them."""
        return Placement(self._boxes(self.rows[start:end + 1]), "", "passage text")

    def place(self, kind: str, num: str, prefix: str | None = None) -> Placement | None:
        if kind == tags.EQUATION:
            return self.equation(num)
        if kind == tags.SECTION:
            return self.section(num)
        return self.theorem_like(kind, num, prefix)

"""The labels a GDM formalization uses for a paper's numbered items: `Theorem 3.3`, `Lemma A.1`, `Eq. (4)`.

An item is `(kind, number)`. Kinds are normalised (`Thm.` is `Theorem`), numbers kept as printed.
"""

from __future__ import annotations

import re

KINDS = {
    "theorem": "Theorem", "theorems": "Theorem", "thm": "Theorem", "thms": "Theorem",
    "lemma": "Lemma", "lemmas": "Lemma", "lemmata": "Lemma", "lem": "Lemma",
    "proposition": "Proposition", "propositions": "Proposition", "prop": "Proposition",
    "corollary": "Corollary", "corollaries": "Corollary", "cor": "Corollary",
    "definition": "Definition", "definitions": "Definition", "defn": "Definition", "def": "Definition",
    "conjecture": "Conjecture", "conjectures": "Conjecture", "conj": "Conjecture",
    "claim": "Claim", "claims": "Claim",
    "remark": "Remark", "remarks": "Remark",
    "example": "Example", "examples": "Example",
    "observation": "Observation", "observations": "Observation", "obs": "Observation",
    "fact": "Fact", "facts": "Fact",
    "assumption": "Assumption", "assumptions": "Assumption",
    "hypothesis": "Hypothesis",
    "problem": "Problem", "problems": "Problem",
    "question": "Question", "questions": "Question",
    "algorithm": "Algorithm", "algorithms": "Algorithm",
    "construction": "Construction",
    "condition": "Condition", "conditions": "Condition",
    "property": "Property", "properties": "Property",
    "exercise": "Exercise", "exercises": "Exercise",
    "principle": "Principle",
    "axiom": "Axiom", "axioms": "Axiom",
    "case": None, "step": None,
}
EQUATION = "Equation"
SECTION = "Section"

_KIND_ALT = "|".join(sorted((k for k, v in KINDS.items() if v), key=len, reverse=True))
NUM = r"(?:[A-Z]{1,2}\.\d+(?:\.\d+)*|\d+(?:\.\d+)*|[A-Z](?![A-Za-z]))(?:[a-z](?![A-Za-z]))?['′]?"
_SEP = r"(?:\s*(?:,|and|&|or|–|—|-|to)\s*)"
# A kind, then one number or a list or range of them.
# The kind is set off from its number by a space, a tilde or a period: `lemma1Set` and `theorem2_aux` are Lean names.
TAG_RE = re.compile(rf"(?<![A-Za-z_])(?P<kind>(?i:{_KIND_ALT}))(?:\.[\s~]*|[\s~]+)(?P<nums>{NUM}(?:{_SEP}{NUM})*)(?![\w])(?P<sub>(?:\s?\([ivxa-h0-9]{{1,5}}\))*)")
EQ_RE = re.compile(r"(?<![A-Za-z])(?:(?:[Ee]q(?:uation)?s?|[Ee]qns?)\.?[\s~]*\(?(?P<a>[A-Z]?\d+(?:\.\d+)*[a-z]?)(?![\d.]*\d)\)?"
                   r"|(?:[Dd]isplays?|[Ii]nequalit(?:y|ies)|[Ii]dentit(?:y|ies)|[Ff]ormulas?)\.?[\s~]*\((?P<b>[A-Z]?\d+(?:\.\d+)*[a-z]?)\))"
                   r"(?:\s*(?:--|–|—|-|to|and)\s*\(?(?P<num2>[A-Z]?\d+(?:\.\d+)*[a-z]?)\)?)?")
# A word needs a space after it (`Section4Main.lean` is a file); `§` does not.
SEC_RE = re.compile(r"(?<![A-Za-z])(?:(?:(?:(?:Sub)?[Ss]ections?|Sec\.)[\s~]+|§\s*)(?P<roman>[IVX]{1,5})(?:[.-](?P<sub>[A-Z]))?(?![\w]|\.\w)"
                    r"|(?:(?:(?:Sub)?[Ss]ections?|Sec\.|Appendix|App\.)[\s~]+|§\s*)(?P<num>\d+(?:\.\d+)*|[A-Z](?![A-Za-z])(?:\.\d+)*)(?![\w.]*\d)(?![A-Za-z])"
                    # `Sections 2--4`, `§§3.1–3.2`, `Sections 2 and 3`: the other sections of a range or list.
                    r"(?P<more>(?:\s*(?:--|–|—|-|to|and|&|,)\s*(?:§\s*)?\d{1,2}(?:\.\d{1,2})*(?![\w.]*\d)(?![A-Za-z]))*))")


def roman(numeral: str) -> int | None:
    """`IV` is 4; None for anything that is not a numeral up to 30."""
    values = {"I": 1, "V": 5, "X": 10}
    if not numeral or any(c not in values for c in numeral):
        return None
    total = 0
    for a, b in zip(numeral, numeral[1:] + " "):
        total += -values[a] if values.get(b, 0) > values[a] else values[a]
    return total if 0 < total <= 30 else None
_NUM_RE = re.compile(NUM)
# A label that names another work's item: `Theorem 1.1 of [EL75]`, `Lemma 2 in Smith (2001)`.
_EXTERNAL = re.compile(r"\s*(?:\([^)]{0,40}\)\s*)?(?:of|in|from)\s+(?:\[|\\cite|`?\\cite|[A-Z][\w-]+(?:\s+(?:et\s+al\.?|and|&)\s*[A-Z]?[\w-]*)?\s*[\[(]\d|[A-Z][\w-]+'s\b|[A-Z][\w-]+\s+et\s+al|the\s+(?:cited|original|companion|referenced)\b|ref\.)")


def _expand(nums: str) -> list[str]:
    """`3.1–3.3` is 3.1, 3.2, 3.3; `3.1, 3.2 and 3.4` the three named."""
    found = [(m.group(0), m.start(), m.end()) for m in _NUM_RE.finditer(nums)]
    out: list[str] = []
    for i, (num, _s, e) in enumerate(found):
        out.append(num)
        if i + 1 < len(found):
            between = nums[e:found[i + 1][1]]
            nxt = found[i + 1][0]
            if re.fullmatch(r"\s*(?:–|—|-|to)\s*", between):
                pa, sa = num.rsplit(".", 1) if "." in num else ("", num)
                pb, sb = nxt.rsplit(".", 1) if "." in nxt else ("", nxt)
                if pa == pb and sa.isdigit() and sb.isdigit() and 0 < int(sb) - int(sa) <= 12:
                    prefix = pa + "." if pa else ""
                    out.extend(f"{prefix}{k}" for k in range(int(sa) + 1, int(sb)))
    return out


def item_id(kind: str, num: str) -> str:
    return f"{kind.lower()}-{num.replace('′', 'p').replace(chr(39), 'p')}"


def label(kind: str, num: str) -> str:
    if kind == EQUATION:
        return f"({num})"
    if kind == SECTION and not num[:1].isdigit():
        return f"Appendix {num}"
    return f"{kind} {num}"


_TEX_KEY = re.compile(r"\\(?:label|ref|eqref|cref|Cref|autoref)\{[^{}]*\}")


_CITATION = re.compile(r"(?<![\w'’-])(?!(?:In|On|At|By|See|Since|From|For|After|Before|As|Of|Cf|Until|Up)\b)"
                       r"[A-Z][\w'’-]+(?:,?\s+(?:et\s+al\.?|and|&)\s*(?:[A-Z][\w'’-]+)?)?,?\s*\(?(?:19|20)\d{2}[a-z]?\)?\s*,?\s*$")


def _cited_before(text: str, start: int) -> bool:
    """`Alamo, Tempo, and Camacho 2009, Theorem 7`: a label right after an author and year is that work's."""
    before = re.sub(r"\(((?:19|20)\d{2}[a-z]?)\)", r" \1 ", text[max(0, start - 120):start])
    clause = re.split(r"[;(]", before)[-1]
    return _CITATION.search(clause) is not None


def find(text: str, sections: bool = False, external: bool = False) -> list[tuple[str, str, int, int]]:
    """Every item a text names: `(kind, number, start, end)`, in order.

    A TeX key is a name, not a number: `\\label{thm 3.8}` may be Theorem 3.7, so keys are blanked first.
    With `external`, labels of other works (`Theorem 1.1 of [EL75]`, `Smith 2001, Lemma 2`) are kept too.
    """
    text = _TEX_KEY.sub(lambda m: " " * len(m.group(0)), text)
    hits: list[tuple[str, str, int, int]] = []
    for m in TAG_RE.finditer(text):
        if not external and (_EXTERNAL.match(text, m.end()) or _cited_before(text, m.start())):
            continue
        word = m.group("kind").lower()
        kind = KINDS.get(word)
        if not kind:
            continue
        # A bare capital after a kind is a lettered item only when written as one (`Theorem A`), never a word.
        nums = m.group("nums")
        for num in _expand(nums):
            if num in {"I", "A"} and re.match(r"[A-Z]\s+[a-z]", text[m.start("nums"):m.start("nums") + 3]):
                continue
            hits.append((kind, num, m.start(), m.end()))
    for m in EQ_RE.finditer(text):
        first = m.group("a") or m.group("b")
        hits.append((EQUATION, first, m.start(), m.end()))
        if m.group("num2"):
            for num in _expand(first + "–" + m.group("num2")):
                if num != first:
                    hits.append((EQUATION, num, m.start(), m.end()))
    if sections:
        for m in SEC_RE.finditer(text):
            # IEEE numbers sections I, II, …: `Section IV` is the section a Roman heading `IV.` opens, Section 4.
            if m.group("roman"):
                value = roman(m.group("roman"))
                if value is None:
                    continue
                # `Section IV.B` is subsection B of Section IV, which IEEE prints as `B.` under `IV.`.
                num = f"{value}.{m.group('sub')}" if m.group("sub") else str(value)
            else:
                num = m.group("num")
            more = m.groupdict().get("more")
            for n in _expand((num + more).replace("--", "–").replace("§", "")) if more else [num]:
                hits.append((SECTION, n, m.start(), m.end()))
    hits.sort(key=lambda h: h[2])
    return hits


_STOP = re.compile(r"(?:\bof|\bin|\bfor|\bfrom|\bvia|\bby|\busing|\bafter|\bbefore|\bsee|\bcf\.?|\bto|\btowards?|"
                   r"\bwithin|\binside|\bduring|\blike|\bunder|\bbehind|\bpreparing|\bused|\bfeeding|\binto|\bwith)"
                   r"\s*(?:the\s+|an?\s+)?(?:\w+\s+){0,2}$", re.I)


def lead(doc: str) -> str:
    """The part of a docstring that says what the declaration is: its opening bold span, else its first clause."""
    text = doc.strip()
    if text.startswith("**"):
        end = text.find("**", 2)
        if end > 0:
            # GDM often puts the label in a parenthesis right after the bold title:
            # `**Hoeffding's inequality** (arXiv:2408.04406, Proposition 1 / Eq. (3))`.
            after = re.match(r"\s*(\((?:[^()]|\([^()]*\))*\))", text[end + 2:])
            return text[2:end] + (" " + after.group(1) if after else "")
    m = re.match(r"(.{0,140}?)(?:[:.](?:\s|$)|—|\n\n|$)", text, re.S)
    return m.group(1) if m else text[:140]


_STOP_ANY = re.compile(r"\b(?:of|in|for|from|via|by|using|after|before|see|cf|to|towards?|within|inside|during|like|"
                       r"under|behind|preparing|used|feeding|into|with|appearing|needed|required|toward|through)\b", re.I)
_OF_PAPER = re.compile(r"\b(?:of|in|from)\s+(?:the|this)\s+(?:paper|article|note|work|manuscript|preprint)\b", re.I)


def blocked(before: str) -> bool:
    """Whether the words before a label make it something the declaration uses rather than states."""
    return bool(_STOP_ANY.search(_OF_PAPER.sub(" ", before)))


def leading_items(doc: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """`(key, mentioned)` items of a docstring: those its lead names as what the declaration is, and the rest."""
    head = lead(doc)
    key: list[tuple[str, str]] = []
    for kind, num, start, _end in find(head, sections=True):
        if blocked(head[:start]):
            continue
        if (kind, num) not in key:
            key.append((kind, num))
    # `Theorem 5 (Section III-D, eq. (27))`: the section is where the result is, not what is stated.
    if any(k != SECTION for k, _n in key):
        located = [i for i in key if i[0] == SECTION]
        key = [i for i in key if i[0] != SECTION]
    else:
        located = []
    mentioned = list(located)
    for kind, num, _s, _e in find(doc):
        if (kind, num) not in key and (kind, num) not in mentioned:
            mentioned.append((kind, num))
    return key, mentioned


def statements(text: str) -> list[tuple[str, str]]:
    """The numbered items a short text names as statements, with a display written beside its statement
    (`Theorem 2 / Eq. (2.7)`) counted once and sections left out: they say where, not what."""
    hits = [h for h in find(text, sections=True) if h[0] != SECTION]
    out: list[tuple[str, str]] = []
    prev = None                     # (kind, start, end, paired) of the previous hit
    for kind, num, start, end in hits:
        if prev and (start, end) == (prev[1], prev[2]):
            paired = prev[3]        # another member of the same range `Eqs. (2.1)–(2.2)`
        else:
            paired = (kind == EQUATION and prev is not None and prev[0] != EQUATION
                      and re.fullmatch(r"\s*/\s*", text[prev[2]:start]) is not None)
        if not paired and (kind, num) not in out:
            out.append((kind, num))
        prev = (kind if not paired else prev[0], start, end, paired)
    return out

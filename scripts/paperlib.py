"""Overlays for arXiv papers that google-deepmind/formal-papers' PaperLib cites, from GDM's own Literature Links.

GDM publishes Literature Links annotations for PaperLib (`annotations/PaperLib/**.jsonl`). Each relates the
works a module draws on to its declarations, almost always as whole works. This keeps only what GDM's own
text says about a numbered part of a cited arXiv work:

  - the work's end in an annotation gives the part as its `title` or `location.section`;
  - or the annotation's note, or the docstring of a declaration it links, names the part next to one of the
    work's authors or its arXiv id: "Towers (1986), Lemma 1.2", "Leep–Shapiro Theorem 1",
    "Theorem 2.6 of Voronov".

A declaration is a key link of a part when GDM gives it for that part alone: its own docstring's lead names
the part and nothing else, or the annotation links that one declaration, by exactMatch or closeMatch, and
names that one part. Everything else GDM ties to the part is a support link.

    paperlib.py extract <formal-papers checkout> <formal-companion checkout> <items.json> [--jobs N]
    paperlib.py produce <items.json> <arXiv id> <pdf> <out dir> --fc <formal-companion> --fp <formal-papers>
                        [--checks F]
    paperlib.py batch <items.json> --pdfs <cache> --fc <formal-companion> --fp <formal-papers> --out <dir>
                      --results <file> [--jobs N] [--checks F]
    paperlib.py patch <items.json> --pdfs <cache> --fp <formal-papers> --into <formal-papers worktree>

`--checks data/paperlib-check.json` leaves out the parts and boxes that failed a check by Claude agents against
GDM's text and the Lean; the file gives every placed part's verdict, with the PDF and boxes that were read and a
hash of its links. With it, `produce` stops, before writing anything, on a paper whose PDF, boxes or links differ
from what was checked, or if `--fp` or the items are at another formal-papers commit, or a Lean file the paper
links differs in `--fp` from that commit. `batch` counts such a paper as failed, as it does a checked paper that is
no longer in the items or has no PDF in `--pdfs`. With or without the check, `batch` deletes the folder of a
paper left with nothing placed, and exits with status 1 if any paper failed.

`patch`, for a GDM PR that is on hold, writes the placed parts into GDM's own sidecars. It doesn't read the check,
and it ignores a `Key` prefix, so it leaves out a `Key Proposition` whose number the paper also prints as a plain
`Proposition` (the four in 1703.06654). An annotation that bundles several works is split into one per work, and
each part boxed on the arXiv PDF gets an annotation of its own, whose subject is the PDF at that version with the
part's page and box and whose objects are the declarations GDM gives for it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import locate  # noqa: E402
import pdflayout  # noqa: E402
import produce as P  # noqa: E402
import tags  # noqa: E402

NS = P.NS
REPO = "https://github.com/google-deepmind/formal-papers"
CHECKED = ("\nClaude agents then checked each box against GDM's text and the Lean, and left out the parts and boxes "
           "that failed; no person has reviewed that check.")
STATEMENT_KINDS = {"Theorem", "Lemma", "Proposition", "Corollary", "Claim", "Conjecture", "Observation", "Fact",
                   "Remark", "Property", "Principle"}
# What may stand between a work's author and the label that names its part: "Towers (1986), Lemma 1.2",
# "Smith and Jones [12, Theorem 3]", "Voronov's Theorem 2.6", "Smith et al. (2019, Lemma 4)".
_FILL = re.compile(r"(?:\s|,|;|:|\(|\)|\[|\]|['’]s\b|\bet\s+al\.?|\band\b|&|–|—|-|\b(?:19|20)\d{2}[a-z]?\b|\b\d{1,3}\b"
                   r"|\b(?:paper|article|preprint|notes?|book|monograph|survey|main|the|see|cf\.?|arXiv:?)\b)*")
_AFTER = re.compile(r"\s*(?:\([^)]{0,30}\)\s*)?\**\s*(?:of|in|from)\b(?:\s+(?:the\s+)?(?:paper|article|work|preprint)?\s*(?:by\s+)?)?")
_CHAIN = re.compile(r"\s*(?:,|;|and|&|or|as well as)\s*")
# Another work's "Name year" between a cited author and a label: `Hopkins 2022 and Furuta 2001, Theorem 3`.
_OTHER_CITATION = re.compile(r"(?<![\w.])[A-Z][\w'’-]+(?:\s+et\s+al\.?)?,?\s+\(?(?:19|20)\d{2}[a-z]?\b")


def clause(flat: str, start: int) -> tuple[int, int | None]:
    """Where the citation clause holding position `start` begins, and the `(` that opens it, if one does.

    Inside brackets a clause runs back to the `(` or a `;`, whatever periods it holds (`Electron. J. Combin.`).
    Outside them it runs back to a `;` or the end of a sentence, where a short capitalised word before the
    period (`Ann. of Math.`) is taken for an abbreviation."""
    depth, semi, sent = 0, None, None
    for i in range(start - 1, max(-1, start - 400), -1):
        c = flat[i]
        if c == ")":
            depth += 1
        elif c == "(":
            if depth == 0:
                return (semi, None) if semi is not None else (i + 1, i)
            depth -= 1
        elif depth == 0 and c == ";" and semi is None:
            semi = i + 1
        elif depth == 0 and sent is None and c == "." and flat[i + 1:i + 2] == " " and flat[i + 2:i + 3].isupper():
            word = re.search(r"(\w+)$", flat[:i])
            if word and (len(word.group(1)) > 5 or word.group(1).islower()):
                sent = i + 1
    found = [x for x in (semi, sent) if x is not None]
    return (max(found) if found else max(0, start - 400)), None


def fold(text: str) -> str:
    """Accents dropped one character at a time, so positions stay put: `Erdős` is `Erdos`."""
    out = []
    for c in text:
        f = "".join(x for x in unicodedata.normalize("NFKD", c) if not unicodedata.combining(x))
        out.append(f if len(f) == 1 else c)
    return "".join(out)


def bare(name: str) -> str:
    return name.replace("«", "").replace("»", "")


def arxiv_of(end: dict) -> str | None:
    x = (end.get("identifiers") or {}).get("arxiv")
    return re.sub(r"v\d+$", "", x.removeprefix("arXiv:")) if x else None


def arxiv_year(ax: str) -> int:
    m = re.search(r"(?:^|/)(\d{2})\d{2}", ax)
    yy = int(m.group(1)) if m else 0
    return 1900 + yy if yy > 90 else 2000 + yy


def work_info(end: dict, ax: str) -> dict:
    fams = []
    for a in (end.get("citation") or {}).get("author") or []:
        fam = (a.get("family") or (a.get("literal") or "").split(" ")[-1]).strip()
        if fam:
            fams.append(fold(fam))
    try:
        year = int((end.get("citation") or {})["issued"]["date-parts"][0][0])
    except (KeyError, IndexError, TypeError, ValueError):
        year = None
    known = set(fams) | {f.split(" ")[-1] for f in fams}
    seeds = {ax} | {n for n in known if len(n) >= 3}
    return {"end": end, "families": fams, "known": sorted(known, key=len, reverse=True),
            "names": sorted(seeds, key=len, reverse=True), "year": year, "axyear": arxiv_year(ax)}


_KIND_WORDS = {k.capitalize() for k in tags.KINDS} | {"Section", "Sections", "Appendix", "Chapter", "Eq", "Equation",
                                                      "Table", "Figure", "Part", "Step", "Case", "Key", "Main"}
_STRONG = r"(?:–|—|-|&|\band\b|,\s*and\b)"
_SEP_ANY = rf"(?:{_STRONG}|,)"
_INITIALS = r"(?:(?:[A-Z]\.(?:-[A-Z]\.)?\s*)+)?"
_NAME = r"(?:(?:van|von|der|den|de|del|della|di|da|du|la|le|dos|ter|ten)\s+)*[A-Z][\w'’]*(?:-[A-Z][\w'’]*)?"


def group(flat: str, s: int, e: int, w: dict) -> tuple[int, int] | None:
    """The author group around the name at `flat[s:e]` (`Halko–Martinsson–Tropp`, `S. Anscombe and A. Fehm`,
    `Smith et al.`), when every name joined into it is an author of `w` and it starts with the first author.
    `Martinsson–Tropp` is not Halko, Martinsson and Tropp's paper; `Lehmann–Romano` is not Chung and Romano's."""
    known = w["known"]
    alt = "|".join(re.escape(k) for k in known)
    names = [flat[s:e]]
    lead = names[0]                                       # the group's leftmost name
    gs, ge = s, e
    while True:                                           # leftwards
        m = re.search(rf"(?<![\w'’])({alt}|{_NAME})\s*({_SEP_ANY})\s*{_INITIALS}$", flat[max(0, gs - 120):gs])
        if not m:
            break
        name = m.group(1)
        if name in known:
            names.append(name)
            lead = name
            gs = max(0, gs - 120) + m.start()
            gs -= len(re.search(rf"{_INITIALS}$", flat[:gs]).group(0))
            continue
        if re.fullmatch(_STRONG, m.group(2).strip()) and name not in _KIND_WORDS:
            return None                                   # `Lehmann–Romano`: a co-author this work does not have
        break
    gs -= len(re.search(rf"{_INITIALS}$", flat[:gs]).group(0))
    et_al = False
    while True:                                           # rightwards
        if re.match(r"\s+et\s+al\b\.?", flat[ge:]):
            et_al = True
            break
        m = re.match(rf"\s*({_SEP_ANY})\s*{_INITIALS}({alt}|{_NAME})(?![\w'’])", flat[ge:])
        if not m:
            break
        name = m.group(2)
        if name in known:
            names.append(name)
            ge += m.end()
            continue
        if re.fullmatch(_STRONG, m.group(1).strip()) and name not in _KIND_WORDS:
            return None
        break
    fams = w["families"]
    if not fams:
        return gs, ge
    first = {fams[0], fams[0].split(" ")[-1]}
    if lead not in first:
        return None                                       # `Martinsson–Tropp §14` cites a later survey, not HMT;
                                                          # `Shpitser, Evans, and Richardson 2018` another paper
    if len(fams) >= 2 and len(names) < 2 and not et_al:
        return None                                       # `Bellec 2023` is not Bellec and Shen's paper
    return gs, ge


_YEAR = re.compile(r"(?<![\d–-])((?:19|20)\d{2})(?![\d–-])")
_LETTER_KINDS = {"Theorem", "Lemma", "Proposition", "Corollary", "Conjecture", "Claim", "Definition", "Remark",
                 "Example", "Problem", "Question", tags.SECTION}


def plausible(kind: str, num: str, flat: str, end: int) -> bool:
    """Not a year read as an equation (`Cardy Formula (2001)`), nor a letter of a formula read as an item
    (`construction M_{Q,W}`)."""
    if kind == tags.EQUATION and re.fullmatch(r"(?:19|20)\d{2}", num):
        return False
    if re.fullmatch(r"[A-Z]", num):
        return kind in _LETTER_KINDS and re.match(r"(?:$|[\s.,;:)\]*])", flat[end:end + 1]) is not None
    return True


def cited_year(flat: str, ge: int) -> int | None:
    m = re.match(r"(?:\s+et\s+al\.?)?(?:['’]s)?\s*[,(]?\s*((?:19|20)\d{2})[a-z]?\b", flat[ge:ge + 24])
    return int(m.group(1)) if m else None


_ARXIV_ID = re.compile(r"(?i)(?:arXiv:?\s*|arxiv\.org/(?:abs|pdf)/)((?:\d{4}\.\d{4,5})|(?:[a-z][a-z.\-]*/\d{7}))")
_VENUE = re.compile(r"(?<![\w.])(?:(?:[A-Z][A-Za-z]*\.?|of|and|&|für|:)\s*){2,}")
_VENUE_JOINS = {"of", "and", "&", "für", ":", "the", "der", "de"}


def _words(s: str) -> list[str]:
    return [t for t in re.split(r"[^\w]+", fold(s).lower()) if t]


def same_venue(span: str, w: dict) -> bool:
    """False when `span` names a journal that is not the work's (`Math. Ann.` beside a Journal of Algebra paper),
    unless it also gives the work's title. A journal is a run of capitalised words with at least one abbreviation
    of three or more letters; it matches when each word starts a word of the work's container title."""
    cit = w["end"].get("citation") or {}
    container = cit.get("container-title")
    if isinstance(container, list):
        container = container[0] if container else None
    if not container:
        return True
    title = " ".join(_words(cit.get("title") or ""))
    if title and len(title) >= 12 and title[:40] in " ".join(_words(span)):
        return True
    have = _words(container)
    acronyms = [a.lower() for a in re.findall(r"\b[A-Z]{2,}\b", fold(container))]
    for m in _VENUE.finditer(span):
        run = m.group(0)
        if not re.search(r"(?<![\w.])[A-Z][A-Za-z]{2,}\.", run):
            continue
        toks = [t for t in _words(run) if t not in _VENUE_JOINS]
        missing = [t for t in toks if not any(h.startswith(t) for h in have)]
        # `Inst. Hautes Études Sci.` is the IHÉS of `Publications mathématiques de l'IHÉS`.
        if missing and not any("".join(t[0] for t in missing) in a for a in acronyms):
            return False
    return True


def attributed(text: str, works: dict[str, dict]) -> list[tuple[str, tuple[str, str], str, int]]:
    """`(arxiv, item, quote, start)` for each part `text` names beside one of `works`' authors or its arXiv id."""
    norm = re.sub(r"\s+", " ", text).strip()
    flat = fold(norm)
    hits = tags.find(flat, sections=True, external=True)
    occ = []                                   # (start, end, arxiv) of each author name or id in the text
    for ax, w in works.items():
        for n in w["names"]:
            for m in re.finditer(rf"(?<![\w]){re.escape(n)}(?![\w])", flat):
                occ.append((m.start(), m.end(), ax))
    # A first author cited with several years (`Simon 2013, Theorem 1.1; Simon 2015, Lemma 7.17`,
    # `Anscombe–Fehm 2016, Theorem 1.1; Anscombe–Fehm 2017, Corollary 5.3`) is several works.
    years: dict[str, set] = defaultdict(set)
    for s, e, ax in occ:
        if works[ax]["families"] and flat[s:e] in (works[ax]["families"][0], works[ax]["families"][0].split(" ")[-1]):
            g = group(flat, s, e, works[ax])
            y = cited_year(flat, g[1] if g else e)
            if y:
                years[ax].add(y)

    def ok(ax: str, s: int, e: int, label: int, lend: int) -> tuple[int, int] | None:
        w = works[ax]
        if flat[s:e] == ax:
            return s, e
        g = group(flat, s, e, w)
        if g is None:
            return None
        # An arXiv id beside the label is the work's own: `Green–Tao in Appendix C.1 of arXiv:math/0604353`.
        if any(i != ax for i in _ARXIV_ID.findall(flat, min(g[0], label), max(g[1], lend) + 40)):
            return None
        # A journal named between the authors and the label is the work's, unless the work's title is there too:
        # `Li and Peng, *Electron. J. Combin.* 29(4) (2022), P4.10, Conjecture 5.2` is not their Discrete Math. paper.
        if g[1] <= label and not same_venue(flat[g[1]:label], w):
            return None
        top = (w["year"] or w["axyear"] + 3) + 2
        # Every year between the authors and the label is this work's: `Elek–Szabó … theorem (2011, Theorem 2)`
        # is their 2011 paper, not the 2005 one.
        if g[1] <= label and any(not w["axyear"] <= int(y) <= top for y in _YEAR.findall(flat, g[1], label)):
            return None
        y = cited_year(flat, g[1])
        if y is not None:
            if not w["axyear"] <= y <= top:
                return None
            if len(years[ax]) > 1:
                ref = w["year"] or w["axyear"]
                best = sorted(years[ax], key=lambda v: abs(v - ref))
                if y != best[0] or abs(best[0] - ref) == abs(best[1] - ref):
                    return None
        return g

    out = []
    prev = None                                # (arxiv, end, quote start) of the last attributed label
    for kind, num, start, end in hits:
        if not plausible(kind, num, flat, end):
            prev = None
            continue
        cands: list[tuple[int, int, str]] = []
        near = [(s, e, ax) for s, e, ax in occ if e <= start and start - e <= 40 and _FILL.fullmatch(flat[e:start])]
        if near:
            last = max(e for _s, e, _a in near)
            cands = [c for c in near if c[1] == last]
        if not cands:
            m = _AFTER.match(flat, end)
            if m:
                after = [(s, e, ax) for s, e, ax in occ if m.end() <= s <= m.end() + 25 and _FILL.fullmatch(flat[m.end():s])]
                if after:
                    first = min(s for s, _e, _a in after)
                    cands = [c for c in after if c[0] == first]
        # `Equation (1) in Bollobás–Nikiforov 2007`: a label followed by `in`, `of` or `from` and a citation belongs
        # to that citation, so unless the citation is one of the works (`Conjecture 1 of Hoang Ly and Emina Soljanin,
        # …, arXiv:2504.14410v1`), neither the label before it nor the clause around it may claim it.
        foreign = False
        if not cands:
            m = _AFTER.match(flat, end)
            n = m and re.match(rf"{_INITIALS}({_NAME})", flat[m.end():])
            if n and n.group(1).split()[-1] not in _KIND_WORDS:
                stop = re.search(r"[;)]", flat[m.end():m.end() + 200])
                hi = m.end() + (stop.start() if stop else 200)
                foreign = (not any(ok(ax, s, e, start, end) for s, e, ax in occ if m.end() <= s and e <= hi)
                           and not any(i in works for i in _ARXIV_ID.findall(flat, m.end(), hi)))
        chained = None
        if not cands and not foreign and prev and prev[1] <= start and _CHAIN.fullmatch(flat[prev[1]:start]):
            chained = prev
        if not cands and not chained and not foreign:
            # The citation clause the label closes: `(Li and Peng, *Electron. J. Combin.* 29(4) (2022), P4.10,
            # Conjecture 5.1)`; a parenthesis with no author takes the phrase just before it:
            # `**Kubis–Vejnar Theorem (2012, Theorem 2.1)**`.
            begin, paren = clause(flat, start)
            spans = [(begin, start)]
            if paren is not None:
                spans.append((clause(flat, paren)[0], paren))
            for lo, hi in spans:
                inside = [(s, e, ax) for s, e, ax in occ if lo <= s and e <= hi]
                if not inside:
                    continue
                last = max(e for _s, e, _a in inside)
                if not _OTHER_CITATION.search(flat, last, start if hi == start else hi):
                    cands = [c for c in inside if c[1] == last]
                break
        if chained:
            out.append((chained[0], (kind, num), chained[2], start))
            prev = (chained[0], end, chained[2])
            continue
        passed = {}
        for s, e, ax in cands:
            g = ok(ax, s, e, start, end)
            if g:
                passed[ax] = g
        if len(passed) == 1:
            ax, (gs, ge) = next(iter(passed.items()))
            q0 = min(gs, start)
            q1 = max(ge, end)
            tail = re.search(r"[.;)](?:\s|$)", flat[q1:q1 + 140])
            q1 = q1 + (tail.end() if tail else min(140, len(flat) - q1))
            quote = ("…" if q0 > 0 else "") + norm[q0:q1].strip() + ("…" if q1 < len(norm) else "")
            out.append((ax, (kind, num), quote, start))
            prev = (ax, end, quote)
        else:
            prev = None
    return out


_PREFIXED = re.compile(r"\b(Key|Main)\s+$")


def prefix_at(flat: str, start: int) -> str:
    """`key` when GDM writes `Key Proposition 2`, the word some papers print before a kind; else ``."""
    m = _PREFIXED.search(flat[max(0, start - 6):start])
    return m.group(1).lower() if m else ""


_STATE: dict = {}


def _init(fp: str, fc: str) -> None:
    sys.path.insert(0, str(Path(fc) / "scripts"))
    sys.path.insert(0, str(Path(fc) / "vendor"))
    from adapters import leanparse  # noqa: E402
    _STATE.update(fp=Path(fp), leanparse=leanparse, modules={})


def module_decls(module: str) -> dict[str, object]:
    cache = _STATE["modules"]
    if module not in cache:
        rel = module.replace(".", "/") + ".lean"
        path = _STATE["fp"] / rel
        table: dict[str, object] = {}
        if path.exists():
            for d in _STATE["leanparse"].parse_file(path, rel=rel):
                if d.anonymous or not d.name:
                    continue
                full = bare(d.full_name)
                parts = full.split(".")
                for k in range(1, len(parts) + 1):
                    table.setdefault(".".join(parts[-k:]), d)
        cache[module] = table
    return cache[module]


def one_file(job: tuple[str, list[tuple[int, dict]]]) -> tuple[list[dict], Counter]:
    rel, anns = job
    counts: Counter = Counter()
    out: list[dict] = []
    for lineno, a in anns:
        works = {}
        for end in a["subject"]:
            ax = arxiv_of(end)
            if ax and ax not in works:
                works[ax] = work_info(end, ax)
        if not works:
            continue
        objs = []
        for o in a.get("object") or []:
            loc = o.get("location") or {}
            # GDM often writes the declaration into `uri` too (`urn:lean:…`, `lean://…`, a file path); the
            # location's module and declaration say the same thing in the standard way.
            if not ("module" in loc and "declaration" in loc and str(loc["module"]).startswith("PaperLib.")):
                counts["object.not_a_paperlib_declaration"] += 1
                continue
            if o.get("uri") not in (None, REPO, REPO + ".git"):
                counts["object.nonstandard_uri"] += 1
            d = module_decls(loc["module"]).get(bare(loc["declaration"]))
            if d is None:
                counts["object.unresolved"] += 1
                continue
            objs.append((loc["module"], d))
        if not objs:
            continue
        ref = f"{rel}:{lineno}"
        relation = a.get("relation")
        found: list[tuple[str, tuple[str, str], str, str, list, str]] = []   # (arxiv, item, where, quote, decls, prefix)
        for ax, w in works.items():
            end = w["end"]
            for where, text in (("title", end.get("title")), ("location", (end.get("location") or {}).get("section"))):
                if not isinstance(text, str):
                    continue
                for kind, num, _s, _e in tags.find(fold(text), sections=True, external=True):
                    if plausible(kind, num, fold(text), _e):
                        found.append((ax, (kind, num), where, text, objs, prefix_at(fold(text), _s)))
        if a.get("note"):
            flat = fold(re.sub(r"\s+", " ", a["note"]).strip())
            for ax, item, quote, _s in attributed(a["note"], works):
                found.append((ax, item, "note", quote, objs, prefix_at(flat, _s)))
        for module, d in objs:
            if d.doc:
                flat = fold(re.sub(r"\s+", " ", d.doc).strip())
                for ax, item, quote, _s in attributed(d.doc, works):
                    found.append((ax, item, "docstring", quote, [(module, d)], prefix_at(flat, _s)))
        for ax, item, where, quote, decls, prefix in found:
            counts[f"part.{where}"] += 1
            for module, d in decls:
                if where == "docstring":
                    head = fold(re.sub(r"\s+", " ", tags.lead(d.doc)))
                    named = {(k, n) for k, n, _s, _e in tags.find(head, sections=True, external=True) if k != tags.SECTION}
                    mine = {i for x, i, _q, s in attributed(head, works) if x == ax and not tags.blocked(head[:s])}
                    key = item in mine and len(named | mine) <= 1
                else:
                    named = {i for x, i, _w, _q, _d, _p in found if x == ax and _w == where}
                    key = len(objs) == 1 and relation in ("exactMatch", "closeMatch") and len(named) == 1
                if key and d.is_definition and item[0] in STATEMENT_KINDS:
                    key = False
                    counts["key.definition_demoted"] += 1
                out.append({
                    "arxiv": ax, "kind": item[0], "num": item[1], "prefix": prefix,
                    "module": module, "declaration": bare(d.full_name), "file": d.file,
                    "line": d.line, "is_definition": bool(d.is_definition), "decl_kind": d.kind,
                    "role": "key" if key else "support", "relation": relation, "work_role": works[ax]["end"].get("role"),
                    "evidence": where, "quote": quote, "annotation": ref,
                })
    return out, counts


def extract(args) -> int:
    fp, fc = args.formal_papers.resolve(), args.fc.resolve()
    commit = subprocess.run(["git", "-C", str(fp), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    jobs: dict[str, list] = defaultdict(list)
    works: dict[str, dict] = {}
    counts: Counter = Counter()
    for f in sorted((fp / "annotations").rglob("*.jsonl")):
        rel = f.relative_to(fp).as_posix()
        for lineno, line in enumerate(f.open(encoding="utf-8"), 1):
            if not line.strip():
                continue
            a = json.loads(line)
            counts["annotations"] += 1
            ends = [e for e in a.get("subject") or [] if arxiv_of(e)]
            if ends:
                counts["annotations.arxiv"] += 1
                jobs[rel].append((lineno, a))
                for e in ends:
                    w = works.setdefault(arxiv_of(e), {"citation": e.get("citation"), "identifiers": e.get("identifiers"),
                                                       "uri": e.get("uri"), "annotations": 0})
                    w["annotations"] += 1
    links: list[dict] = []
    with ProcessPoolExecutor(max_workers=args.jobs, initializer=_init, initargs=(str(fp), str(fc))) as pool:
        for got, c in pool.map(one_file, sorted(jobs.items()), chunksize=16):
            links.extend(got)
            counts.update(c)
    by_work: dict[str, dict] = defaultdict(dict)
    for ln in links:
        # `Key Proposition 2` and a plain `Proposition 2` are different items of a paper that prints both.
        key = f"{ln['kind']}|{ln['num']}" + (f"|{ln['prefix']}" if ln["prefix"] else "")
        item = by_work[ln["arxiv"]].setdefault(key, {"kind": ln["kind"], "num": ln["num"]}
                                               | ({"prefix": ln["prefix"]} if ln["prefix"] else {}) | {"links": {}})
        have = item["links"].get(ln["declaration"])
        ev = {k: ln[k] for k in ("evidence", "quote", "annotation", "relation", "work_role")}
        if have is None:
            item["links"][ln["declaration"]] = {k: ln[k] for k in ("module", "declaration", "file", "line", "is_definition",
                                                                    "decl_kind", "role")} | {"evidence": [ev]}
        else:
            if ln["role"] == "key":
                have["role"] = "key"
            if all(x["quote"] != ev["quote"] for x in have["evidence"]):
                have["evidence"].append(ev)
    result = {"formal_papers": {"repository": REPO, "commit": commit}, "counts": dict(sorted(counts.items())), "works": {}}
    for ax in sorted(by_work):
        items = by_work[ax]
        for it in items.values():
            it["links"] = sorted(it["links"].values(), key=lambda x: (x["role"] != "key", x["module"], x["line"]))
        result["works"][ax] = works[ax] | {"items": dict(sorted(items.items()))}
    args.out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    n_items = sum(len(w["items"]) for w in result["works"].values())
    n_key = sum(1 for w in result["works"].values() for it in w["items"].values() if any(l["role"] == "key" for l in it["links"]))
    print(json.dumps({"works": len(result["works"]), "items": n_items, "items_with_key": n_key} | dict(counts)))
    return 0


# ---------------------------------------------------------------------------- overlays

def lean_end(fp: Path, commit: str, snips, link: dict, lines_cache: dict) -> dict:
    rel = link["file"]
    if rel not in lines_cache:
        lines_cache[rel] = (fp / rel).read_text(encoding="utf-8").split("\n")
    lines = lines_cache[rel]
    start = link["line"] - 1
    code = snips.code_line_starts(lines)
    end = snips.declaration_end(lines, start, code)
    text = snips.definition_text(lines, start, code) if link["is_definition"] else snips.statement_text(lines, start, end)
    return {
        "type": "lean", "uri": REPO, "version": commit,
        "location": {"declaration": link["declaration"], "module": link["module"]},
        "role": link["role"],
        "extensions": {NS: {
            "declaration": {"id": link["declaration"], "kind": link["decl_kind"]},
            "snippet": {"text": text, "line": link["line"], "truncated": snips.MARKER in text},
            "destination": {"resolution": "exact", "href": f"{REPO}/blob/{commit}/{rel}", "fragment": f"L{link['line']}-L{end}"},
        }},
    }


_WHERE = {"title": "annotation names the part as", "location": "annotation places it at",
          "note": "annotation note says", "docstring": "docstring says"}


def links_sha256(links: list[dict]) -> str:
    """Pins what a check read of a part on GDM's side: its declarations, their roles and GDM's quotes."""
    return hashlib.sha256(json.dumps(links, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def said(ev: dict) -> str:
    where = _WHERE[ev["evidence"]]
    ann = ev["annotation"].rsplit(":", 1)
    return f"GDM's {where}: “{P._trim(ev['quote'], 360)}” ({ann[0]}, line {ann[1]})"


def produce_one(items: dict, ax: str, pdf: Path, out: Path, fc: Path, fp: Path, checks: dict | None = None) -> dict:
    leanparse, snips, _yamlio, defaults, shards = P.fc_imports(fc)
    work = items["works"][ax]
    commit = items["formal_papers"]["commit"]
    m = re.search(r"(v\d+)\.pdf$", pdf.name)
    ident = ax + (m.group(1) if m else "")
    verdicts = None
    if checks is not None:
        if checks["formal_papers"] != commit:
            raise SystemExit(f"the check read formal-papers {checks['formal_papers'][:9]}, not {commit[:9]}")
        head = subprocess.run(["git", "-C", str(fp), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        if head != commit:
            raise SystemExit(f"--fp is at {head[:9] or 'no commit'}, but the parts were read at formal-papers {commit[:9]}")
        # The Lean text is read from the checkout's files, so each file the links name must be the commit's.
        for rel in sorted({link["file"] for item in work["items"].values() for link in item["links"]}):
            want = subprocess.run(["git", "-C", str(fp), "rev-parse", "--verify", "-q", f"{commit}:{rel}"],
                                  capture_output=True, text=True).stdout.strip()
            have = subprocess.run(["git", "-C", str(fp), "hash-object", "--no-filters", "--", rel],
                                  capture_output=True, text=True).stdout.strip()
            if not want or have != want:
                raise SystemExit(f"--fp's {rel} is not the file at formal-papers {commit[:9]}")
        # A paper the check never read had nothing placed, so it has no verdicts.
        checked = checks["works"].get(ax, {"version": ident[len(ax):], "parts": {}})
        if ax + checked["version"] != ident:
            raise SystemExit(f"{ax}: the check read {ax}{checked['version']}, not {ident}")
        verdicts = checked["parts"]
    source_id = f"arxiv-{ident}".replace("/", "-")
    sha, size, npages = P.pdf_info(pdf)
    if verdicts and checked["pdf_sha256"] != sha:
        raise SystemExit(f"{ax}: the check read another PDF of {ident}, with sha256 {checked['pdf_sha256'][:12]}…")
    cit = dict(work.get("citation") or {})
    title = P.latex_title(str(cit.get("title") or ax))
    authors = cit.get("author") or []
    citation = {"id": source_id, "type": cit.get("type") or "article", "title": title, "author": authors,
                "URL": f"https://arxiv.org/abs/{ident}"}
    for k in ("issued", "DOI", "container-title"):
        if cit.get(k):
            citation[k] = cit[k]
    ids = {"arxiv": f"arXiv:{ident}"}
    for k, v in (work.get("identifiers") or {}).items():
        if k != "arxiv":
            ids[k] = v
    pdf_end = {"type": "pdf", "uri": f"https://arxiv.org/pdf/{ident}", "version": ident[len(ax):] or None, "sha256": sha,
               "citation": citation, "identifiers": ids,
               "extensions": {NS: {"source_id": source_id, "bytes": size, "physical_page_count": npages}}}
    if not pdf_end["version"]:
        del pdf_end["version"]
    doc = locate.Document(pdflayout.layout(pdf))
    lines_cache: dict = {}
    records, report_items = [], []
    for key, it in sorted(work["items"].items(), key=lambda kv: (kv[1]["kind"], kv[1]["num"])):
        kind, num, prefix = it["kind"], it["num"], it.get("prefix")
        label = (f"{prefix.capitalize()} " if prefix else "") + tags.label(kind, num)
        iid = (f"{prefix}-" if prefix else "") + tags.item_id(kind, num)
        links = it["links"]
        has_key = any(l["role"] == "key" for l in links)
        row = {"item": label, "key": sum(l["role"] == "key" for l in links),
               "support": sum(l["role"] != "key" for l in links)}
        verdict = (verdicts or {}).get(iid, {})
        place = doc.place(kind, num, prefix)
        if verdicts is not None:
            now = [{"page": b.page, "rect": b.rect} for b in place.boxes] if place else []
            if now != verdict.get("boxes", []):
                raise SystemExit(f"{ax}: {label} is boxed at {json.dumps(now)}, but the check read "
                                 f"{json.dumps(verdict.get('boxes', []))}")
            if verdict and verdict["links_sha256"] != links_sha256(links):
                raise SystemExit(f"{ax}: {label} has other links than the check read")
        dropped = verdict.get("boxes_failed", [])
        if verdict.get("verdict") == "fail":
            row["failed_check"] = verdict["holds"]
            place = None
        elif dropped:
            row["boxes_failed_check"] = dropped
        boxes = [(n, b) for n, b in enumerate(place.boxes) if n not in dropped] if place else []
        if not boxes:
            row["placed"] = False
            report_items.append(row)
            continue
        row.update(placed=True, method=place.method, pages=sorted({b.page for _, b in boxes}))
        report_items.append(row)
        subject = []
        for n, box in boxes:
            end = json.loads(json.dumps(pdf_end))
            end["location"] = {"page": box.page, "rect": box.rect}
            end["title"] = label if place.printed == label else f"{label} (printed {place.printed})"
            end["extensions"][NS]["region"] = f"{iid}@{n}"
            subject.append(end)
        for link in links:
            rec = {"id": iid, "kind": kind.lower()}
            if has_key and kind != tags.SECTION:
                rec["status"] = "formalized"
            rels = sorted({ev["relation"] for ev in link["evidence"] if ev.get("relation")})
            rec["note"] = " ".join([said(ev) for ev in link["evidence"]]
                                   + ([f"GDM relates the paper to it by {', '.join(rels)}."] if rels else []))
            rec["subject"] = subject
            rec["object"] = [lean_end(fp, commit, snips, link, lines_cache)]
            rec["extensions"] = {NS: {
                "locator": {"physical": sorted({b.page for _, b in boxes})},
                "provenance": {"actor": "tool",
                               "method": "GDM PaperLib " + "/".join(sorted({ev["evidence"] for ev in link["evidence"]}))
                                         + f"; box by printed label ({place.method})",
                               "confirmed_by_human": False},
            }}
            records.append(rec)
    stray = set(verdicts or {}) - {(f"{it['prefix']}-" if it.get("prefix") else "") + tags.item_id(it["kind"], it["num"])
                                     for it in work["items"].values()}
    if stray:
        raise SystemExit(f"{ax}: the check has verdicts for parts GDM does not name: {', '.join(sorted(stray))}")
    ann = out / "annotations"
    if ann.exists():
        subprocess.run(["rm", "-rf", str(ann)], check=True)
    by_section: dict[str, list[dict]] = defaultdict(list)
    for rec in records:
        num = rec["id"].rsplit("-", 1)[1]
        sec = num.split(".")[0] if "." in num else ("eq" if rec["kind"] == "equation" else "items")
        by_section[re.sub(r"[^0-9A-Za-z._-]", "-", sec) or "items"].append(rec)
    want: dict[str, dict] = {}
    for sec, recs in by_section.items():
        recs.sort(key=lambda r: (r["subject"][0]["location"]["page"], r["subject"][0]["location"]["rect"][1], r["id"]))
        for path, rec in zip(shards.layout(recs), recs):
            want[f"{sec}/{path}"] = rec
    if want:
        for rel, data in defaults.files(want, shards.defaults_folders(want)).items():
            q = ann / rel
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_bytes(data)
    names = ", ".join(a.get("literal") or " ".join(x for x in (a.get("given"), a.get("family")) if x) for a in authors)
    config = {
        "schema": "formal-companion/overlay-config", "schema_version": 1,
        "source_id": source_id,
        "title": f"{P.plain_title(title)} (arXiv:{ident}), linked to Google DeepMind's PaperLib",
        "lede": ("Each numbered part of this paper that Google DeepMind's PaperLib names, boxed where the page prints "
                 "its label and linked to the PaperLib declarations GDM ties to it. The part comes from GDM's "
                 "Literature Links annotation itself or from a note or docstring that cites it beside the authors' "
                 "names. A key declaration is one GDM gives for that part alone. The links are GDM's own claims, "
                 "unreviewed; the boxes are placed automatically"
                 + ("." if verdicts is None else
                    ", and Claude agents then checked each one against GDM's text and the Lean, leaving out the parts "
                    "and boxes that failed. No person has reviewed that check.")),
        "back_link": {"href": "../../index.html", "text": "Back to the library"},
        "display": {"minimal": True, "strip_prefix": "PaperLib."},
        "storage_key": f"gdm-paperlib-{source_id}",
        "pdf": {"file_name": f"{source_id}.pdf", "cache_dir": ".lake/overlay-pdf",
                "route": f"/__overlay_pdf__/{source_id}.pdf", "remote": True},
        "site": {"output_root": "site", "index": "index.html", "mount": "pdf-overlay", "link_text": "Source overlay"},
        "build": {"commands": []},
        "serve": {"host": "127.0.0.1", "port": 8000},
    }
    (out / "pdf-overlay").mkdir(parents=True, exist_ok=True)
    (out / "pdf-overlay" / "overlay.config.json").write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    site = out / "site"
    site.mkdir(exist_ok=True)
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    (site / "index.html").write_text(f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{esc(title)}: GDM PaperLib overlay</title>
</head>
<body>
<h1>{esc(title)}</h1>
<p>{esc(names)}, arXiv:{esc(ident)}, with each numbered part that Google DeepMind's
<a href="{REPO}/tree/{commit}/annotations">PaperLib annotations</a> name linked to the
PaperLib declarations they give for it.</p>
<p>The links are Google DeepMind's own claims, read from their Literature Links annotations, notes and docstrings
at {commit[:9]}; nobody has reviewed them here.{CHECKED if verdicts is not None else ""}</p>
<!-- formal-companion-overlay-link -->
<p class="formal-companion-overlay-link"><a href="pdf-overlay/viewer/index.html">Source overlay</a></p>
<!-- /formal-companion-overlay-link -->
</body>
</html>
""")
    report = {
        "work": ax, "arxiv": ident, "title": title, "formal_papers": commit,
        "pdf": {"sha256": sha, "bytes": size, "pages": npages}, "records": len(records), "items": report_items,
        "placed": sum(r["placed"] for r in report_items), "linked": len(report_items),
        **({} if verdicts is None else
           {"left_out_by_check": {"parts": sum("failed_check" in r for r in report_items),
                                  "boxes": sum(len(r.get("boxes_failed_check", [])) for r in report_items)}}),
        "key_items": sum(1 for r in report_items if r["key"]),
        "key_items_placed": sum(1 for r in report_items if r["key"] and r["placed"]),
    }
    (out / "produce-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def run(argv, cwd=None) -> tuple[int, str]:
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip()


def batch(args) -> int:
    items = json.loads(args.items.read_text())
    cf = str(args.fc / "bin" / "cf")
    results = {}

    def one(ax: str) -> tuple[str, dict]:
        pdfs = sorted(args.pdfs.glob(f"{ax}v*.pdf"), key=lambda q: int(re.search(r"v(\d+)\.pdf$", q.name).group(1)))
        if not pdfs:
            return ax, {"status": "no pdf"}
        out = args.out / ax.replace("/", "-")
        code, log = run([sys.executable, __file__, "produce", str(args.items), ax, str(pdfs[-1]), str(out),
                         "--fc", str(args.fc), "--fp", str(args.fp)] + (["--checks", str(args.checks)] if args.checks else []))
        if code:
            return ax, {"status": "produce failed", "log": log[-600:]}
        report = json.loads((out / "produce-report.json").read_text())
        row = {k: report[k] for k in ("arxiv", "records", "linked", "placed", "key_items", "key_items_placed",
                                      "left_out_by_check") if k in report}
        if report["records"] == 0:
            shutil.rmtree(out)
            row["status"] = "nothing placed"
            return ax, row
        for step in (["overlay", "sync", str(out)], ["overlay", "check", str(out)]):
            code, log = run([cf, *step])
            if code:
                row.update(status=f"{step[1]} failed", log=log[-600:])
                return ax, row
        code, log = run([sys.executable, "-I", "-B", "pdf-overlay/tools/build_site.py"], cwd=out)
        row["status"] = "ok" if code == 0 else "build_site failed"
        if code:
            row["log"] = log[-600:]
        return ax, row

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for ax, row in pool.map(one, sorted(items["works"])):
            results[ax] = row
            print(row.get("status"), ax, {k: row.get(k) for k in ("linked", "placed", "key_items", "key_items_placed")}, flush=True)
    args.results.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    ok = [r for r in results.values() if r.get("status") == "ok"]
    print(f"{len(ok)} ok of {len(results)}; items placed {sum(r['placed'] for r in ok)}/{sum(r['linked'] for r in ok)}, "
          f"key items placed {sum(r['key_items_placed'] for r in ok)}/{sum(r['key_items'] for r in ok)} in the ok ones")
    if args.checks:
        left = [r["left_out_by_check"] for r in results.values() if "left_out_by_check" in r]
        print(f"left out by the check: {sum(x['parts'] for x in left)} parts, {sum(x['boxes'] for x in left)} boxes")
    failed = {ax: r["status"] for ax, r in results.items() if r["status"].endswith("failed")}
    if args.checks:
        checked = json.loads(args.checks.read_text())["works"]
        failed |= {ax: "checked, but not in the items" for ax in checked if ax not in items["works"]}
        failed |= {ax: "checked, but no pdf" for ax in checked if results.get(ax, {}).get("status") == "no pdf"}
    if failed:
        print(f"{len(failed)} failed: " + ", ".join(f"{ax} ({status})" for ax, status in sorted(failed.items())))
    return 1 if failed else 0


def _version(q: Path) -> int:
    return int(re.search(r"v(\d+)\.pdf$", q.name).group(1))


def _same_declaration(obj: dict, name: str) -> bool:
    d = bare(str((obj.get("location") or {}).get("declaration") or ""))
    return bool(d) and (d == name or name.endswith("." + d) or d.endswith("." + name))


def patch(args) -> int:
    items = json.loads(args.items.read_text())
    fp, into = args.fp.resolve(), args.into.resolve()
    placed: dict[tuple, tuple] = {}
    for ax, w in items["works"].items():
        pdfs = sorted(args.pdfs.glob(f"{ax}v*.pdf"), key=_version)
        if not pdfs:
            continue
        pdf = pdfs[-1]
        version = "v" + str(_version(pdf))
        sha = P.pdf_info(pdf)[0]
        doc = locate.Document(pdflayout.layout(pdf))
        for it in w["items"].values():
            place = doc.place(it["kind"], it["num"])
            if place and place.boxes:
                placed[(ax, it["kind"], it["num"])] = (ax + version, version, sha, place)
    parts: dict[str, dict] = defaultdict(dict)       # annotation ref -> {(ax, kind, num): {"decls", "quotes"}}
    for ax, w in items["works"].items():
        for it in w["items"].values():
            if (ax, it["kind"], it["num"]) not in placed:
                continue
            for link in it["links"]:
                for ev in link["evidence"]:
                    got = parts[ev["annotation"]].setdefault((ax, it["kind"], it["num"]), {"decls": [], "quotes": []})
                    if link["declaration"] not in got["decls"]:
                        got["decls"].append(link["declaration"])
                    if ev["quote"] not in got["quotes"]:
                        got["quotes"].append(ev["quote"])
    by_file: dict[str, dict[int, dict]] = defaultdict(dict)
    for ref, got in parts.items():
        rel, line = ref.rsplit(":", 1)
        by_file[rel][int(line)] = got
    counts: Counter = Counter()
    for rel, lines_parts in sorted(by_file.items()):
        lines = (fp / rel).read_text(encoding="utf-8").split("\n")
        out = []
        for i, line in enumerate(lines, 1):
            got = lines_parts.get(i)
            if not got:
                out.append(line)
                continue
            a = json.loads(line)
            counts["annotations.touched"] += 1
            # Ends on one side are taken jointly; GDM's bundled works are separate citations, each with its role.
            if len(a["subject"]) > 1:
                counts["annotations.split"] += 1
                counts["annotations.from_split"] += len(a["subject"])
                for end in a["subject"]:
                    out.append(json.dumps({**a, "subject": [end]}))
            else:
                out.append(line)
            for (ax, kind, num), g in sorted(got.items()):
                ident, version, sha, place = placed[(ax, kind, num)]
                orig = next(e for e in a["subject"] if arxiv_of(e) == ax)
                label = tags.label(kind, num)
                subject = []
                for box in place.boxes:
                    end = {"type": "pdf", "uri": f"https://arxiv.org/pdf/{ident}", "version": version, "sha256": sha,
                           "location": {"page": box.page, "rect": box.rect}, "title": label}
                    for k in ("role", "citation", "identifiers"):
                        if orig.get(k) is not None:
                            end[k] = orig[k]
                    subject.append(end)
                objs = [o for o in a["object"] if any(_same_declaration(o, d) for d in g["decls"])]
                new = {"subject": subject, "object": objs}
                if a.get("relation"):
                    new["relation"] = a["relation"]
                new["kind"] = kind.lower()
                new["note"] = " ".join(f"“{q.strip()}”" for q in g["quotes"])
                out.append(json.dumps(new))
                counts["annotations.parts_added"] += 1
        target = into / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(out), encoding="utf-8")
        counts["files"] += 1
    print(json.dumps(dict(counts)))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("formal_papers", type=Path)
    e.add_argument("fc", type=Path)
    e.add_argument("out", type=Path)
    e.add_argument("--jobs", type=int, default=8)
    pr = sub.add_parser("produce")
    pr.add_argument("items", type=Path)
    pr.add_argument("arxiv")
    pr.add_argument("pdf", type=Path)
    pr.add_argument("out", type=Path)
    pr.add_argument("--fc", type=Path, required=True)
    pr.add_argument("--fp", type=Path, required=True)
    pr.add_argument("--checks", type=Path)
    b = sub.add_parser("batch")
    b.add_argument("items", type=Path)
    b.add_argument("--pdfs", type=Path, required=True)
    b.add_argument("--fc", type=Path, required=True)
    b.add_argument("--fp", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--results", type=Path, required=True)
    b.add_argument("--jobs", type=int, default=4)
    b.add_argument("--checks", type=Path)
    pa = sub.add_parser("patch")
    pa.add_argument("items", type=Path)
    pa.add_argument("--pdfs", type=Path, required=True)
    pa.add_argument("--fp", type=Path, required=True)
    pa.add_argument("--into", type=Path, required=True)
    args = ap.parse_args()
    if args.cmd == "patch":
        return patch(args)
    if args.cmd == "extract":
        return extract(args)
    if args.cmd == "produce":
        report = produce_one(json.loads(args.items.read_text()), args.arxiv, args.pdf, args.out, args.fc.resolve(),
                             args.fp.resolve(), json.loads(args.checks.read_text()) if args.checks else None)
        print(json.dumps({k: report[k] for k in ("arxiv", "records", "linked", "placed", "key_items", "key_items_placed")}))
        return 0
    return batch(args)


if __name__ == "__main__":
    raise SystemExit(main())

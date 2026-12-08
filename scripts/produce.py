"""One overlay for one formalized arXiv paper of google-deepmind/formal-papers-<period>.

Reads the work's own claims, never a model's, from three places: a declaration's
docstring, the README's correspondence tables, and the declaration lists in the
module docs. A declaration is a key link of an item when GDM's text gives it for
that item alone (a docstring opening `**Theorem 3.3** ...`, a table row or list
line naming one item); declarations GDM gives for several items at once, or only
mentions, are support links. Each record quotes the GDM text it comes from. Each
item is boxed on the arXiv PDF where the page prints its label (`locate.py`), and
GDM's formalization notes that name the item are added to its note.

A declaration GDM files under a whole section is boxed at the section's heading,
unless GDM also links it to a numbered item that has a box. With `--placements`
(data/section-placements.json), the one place a model's reading enters: a declaration
that Claude agents placed on a statement printed in that section, and two more agents
confirmed, is boxed there instead, and its record says so.

    produce.py <work checkout> <pdf> <out dir> --repo <owner/name> --commit <sha> --path <arxiv/ID>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import locate  # noqa: E402
import pdflayout  # noqa: E402
import tags  # noqa: E402

NS = "org.mathlib-initiative.formal-companion.overlay"
LABEL_RE = re.compile(r"\\label\{([^{}]+)\}")
PASSAGE = "Passage"     # an unnumbered passage of a section: (PASSAGE, (section number, page, n))


def item_label(item: tuple) -> str:
    kind, num = item
    if kind == PASSAGE:
        sec, page, n = num
        return f"{tags.label(tags.SECTION, sec)}, p. {page}" + (f" ({n})" if n > 1 else "")
    return tags.label(kind, num)


def item_ident(item: tuple) -> str:
    kind, num = item
    if kind == PASSAGE:
        sec, page, n = num
        return f"passage-{tags.item_id(tags.SECTION, sec).split('-', 1)[1]}-p{page}" + (f"-{n}" if n > 1 else "")
    return tags.item_id(kind, num)


def drop_boxed_elsewhere(links: dict, places: dict, counts: dict) -> None:
    """A declaration GDM also links to a numbered item that has a box is not repeated on a section heading."""
    boxed = {key for item, linked in links.items() if item[0] != tags.SECTION and places.get(item)
             and places[item].boxes for key in linked}
    for item in [i for i in links if i[0] == tags.SECTION]:
        for key in [k for k in links[item] if k in boxed]:
            del links[item][key]
            counts["section.boxed_elsewhere"] += 1
        if not links[item]:
            del links[item]


def parse_label(label: str) -> tuple[str, str] | None:
    """`Theorem 6` -> ("Theorem", "6"); `(25)` -> equation 25; `Section 3.4` / `Appendix B` -> a section."""
    label = label.strip()
    if label.startswith("(") and label.endswith(")"):
        return tags.EQUATION, label[1:-1]
    if label.startswith(("Section ", "Appendix ")):
        return section_item(label)
    hits = [(k, n) for k, n, _s, _e in tags.find(label)]
    return hits[0] if len(hits) == 1 else None


def renumber(links: dict, notes: dict, row_labels: dict, printed: dict, counts: dict) -> dict:
    """Move GDM's links from the label GDM writes to the one the PDF prints (data/versions.json `printed`).

    Every label is taken out before any is put back, so a shift like (3.32) -> (3.31), (3.33) -> (3.32) moves each
    link once. Returns `{(printed item, declaration key): GDM's label}`."""
    taken = []
    for gdm_label, label in printed.items():
        src, dst = parse_label(gdm_label), parse_label(label)
        if not src or not dst:
            raise SystemExit(f"data/versions.json: cannot read {gdm_label!r} -> {label!r}")
        taken.append((gdm_label, dst, links.pop(src, {}), notes.pop(src, []), row_labels.pop(src, [])))
    renamed = {}
    for gdm_label, dst, linked, note, rows in taken:
        for key, value in linked.items():
            have = links[dst].get(key)
            if have is None or (have[1] != "key" and value[1] == "key"):
                links[dst][key] = value
                renamed[(dst, key)] = gdm_label
        counts["renumbered"] += bool(linked)
        if note:
            notes[dst] = list(notes.get(dst) or []) + note
        if rows:
            row_labels[dst] = list(row_labels.get(dst) or []) + rows
    return renamed


def section_item(label: str) -> tuple[str, str]:
    for head in ("Appendix ", "Section "):
        if label.startswith(head):
            return tags.SECTION, label[len(head):]
    raise SystemExit(f"data/section-placements.json: not a section: {label}")


def apply_placements(links: dict, places: dict, doc, entry: dict, counts: dict) -> dict:
    """Move each declaration that Claude agents placed on a statement printed in its section there.

    Passages of one section that share rows on a page become one passage, boxed over all their rows. Returns
    `{(item, key): section label}` for the links it moved; a placement whose statement the page does not show, or
    whose declaration is no longer filed under that section, moves nothing and is counted."""
    # Passages first: their spans, merged where they share rows, numbered by position within (section, page).
    spans: dict = {}
    for sec_label, by_name in entry["sections"].items():
        sec = section_item(sec_label)
        for name, p in by_name.items():
            if p["target"] == "passage":
                span = doc.passage_span(p["page"], p["first_words"], p["last_words"])
                if span:
                    spans.setdefault((sec, p["page"]), []).append([*span, (name, sec_label)])
    passage_of: dict = {}
    for (sec, page), found in spans.items():
        merged: list[list] = []
        for start, end, who in sorted(found, key=lambda x: (x[0], x[1])):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
                merged[-1][2].append(who)
            else:
                merged.append([start, end, [who]])
        for n, (start, end, whos) in enumerate(merged, 1):
            item = (PASSAGE, (sec[1], page, n))
            places[item] = doc.span(start, end)
            for who in whos:
                passage_of[who] = item
    moved = {}
    for sec_label, by_name in entry["sections"].items():
        sec = section_item(sec_label)
        used = set()
        for key, value in list(links.get(sec, {}).items()):
            name = bare(value[0].full_name)
            p = by_name.get(name)
            if not p:
                continue
            used.add(name)
            if p["target"] == "passage":
                target = passage_of.get((name, sec_label))
            else:
                target = parse_label(p["label"] if p["target"] == "statement" else f"({p['label'].strip('() ')})")
                if target and target not in places:
                    places[target] = doc.place(*target)
            if target is None or target[0] == tags.SECTION:
                counts["placement.not_found"] += 1
                continue
            if not places.get(target) or not places[target].boxes:
                counts["placement.not_found"] += 1
                continue
            d, _role, method, origin, quote = value
            have = links[target].get(key)
            if have is None or (have[1] != "key" and p["role"] == "key"):
                links[target][key] = (d, p["role"], method, origin, quote)
                moved[(target, key)] = sec_label
            del links[sec][key]
            counts["placement.moved"] += 1
        counts["placement.unused"] += len(set(by_name) - used)
        if sec in links and not links[sec]:
            del links[sec]
    return moved



def fc_imports(fc: Path):
    sys.path.insert(0, str(fc / "scripts"))
    sys.path.insert(0, str(fc / "vendor"))
    from adapters import leanparse, leansnippets  # noqa: E402
    from adapters import yamlio  # noqa: E402
    from overlay import defaults, shards  # noqa: E402
    return leanparse, leansnippets, yamlio, defaults, shards


def _trim(text: str, limit: int = 320) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "\u2026"


def _around(doc: str, item: tuple[str, str]) -> str:
    """The sentence of a docstring that names an item, else its opening."""
    flat = re.sub(r"\s+", " ", doc).strip()
    for kind, num, start, end in tags.find(flat, sections=True):
        if (kind, num) == item:
            left = max(flat.rfind(". ", 0, start) + 2, start - 160, 0)
            right = flat.find(". ", end)
            right = len(flat) if right < 0 else right + 1
            return ("\u2026" if left > 0 else "") + flat[left:min(right, end + 160)].strip()
    return tags.lead(doc)


def bare(name: str) -> str:
    return name.replace("«", "").replace("»", "")


# ---------------------------------------------------------------------------- README

def md_tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    tables, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        if lines[i].lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            head = [c.strip() for c in lines[i].strip().strip("|").split("|")]
            rows, j = [], i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                rows.append([c.strip() for c in re.split(r"(?<!\\)\|", lines[j].strip().strip("|"))])
                j += 1
            tables.append((head, rows))
            i = j
        else:
            i += 1
    return tables


def sections(text: str) -> dict[str, str]:
    out, name, buf = {}, None, []
    for line in text.split("\n"):
        if line.startswith("## "):
            if name:
                out[name] = "\n".join(buf)
            name, buf = line[3:].strip(), []
        elif name:
            buf.append(line)
    if name:
        out[name] = "\n".join(buf)
    return out


def note_paragraphs(body: str) -> list[str]:
    """The list items (and plain paragraphs) of a README section, each joined onto one line."""
    out, cur = [], []
    for line in body.split("\n"):
        if re.match(r"^\s*(?:[-*]|\d+\.)\s+", line) and not line.startswith("    "):
            if cur:
                out.append(" ".join(cur))
            cur = [re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line).strip()]
        elif not line.strip():
            if cur:
                out.append(" ".join(cur))
            cur = []
        else:
            cur.append(line.strip())
    if cur:
        out.append(" ".join(cur))
    return [p for p in out if len(p) > 20]


def _split_colon(text: str) -> tuple[str, str, str]:
    """`(head, ":", tail)` at the first colon outside backticks and brackets, or `(text, "", "")`."""
    depth, tick = 0, False
    for i, ch in enumerate(text):
        if ch == "`":
            tick = not tick
        elif not tick and ch in "([{":
            depth += 1
        elif not tick and ch in ")]}":
            depth = max(depth - 1, 0)
        elif ch == ":" and not tick and depth == 0 and (i + 1 == len(text) or text[i + 1] in " \n"):
            return text[:i], ":", text[i + 1:]
    return text, "", ""


STATEMENT_KINDS = {"Theorem", "Lemma", "Proposition", "Corollary", "Claim", "Conjecture", "Observation", "Fact",
                   "Remark", "Property", "Principle"}
NOTE_SECTIONS = ("Formalization Notes", "Refuted Key Results", "Conditional Hypotheses", "Formalization notes")


# ---------------------------------------------------------------------------- the work

class Work:
    def __init__(self, root: Path, repo: str, commit: str, path: str, fc: Path, paperlib_git: Path | None):
        self.root, self.repo, self.commit, self.path = root, repo, commit, path
        self.leanparse, self.snips, yamlio, self.defaults, self.shards = fc_imports(fc)
        self.meta = yamlio.load_yaml_text((root / "formalization.yaml").read_text(encoding="utf-8"))
        self.readme = (root / "README.md").read_text(encoding="utf-8")
        self.paperlib_git = paperlib_git
        manifest = json.loads((root / "lake-manifest.json").read_text(encoding="utf-8"))
        self.paperlib_rev = next((p.get("rev") for p in manifest.get("packages", []) if p.get("name") == "PaperLib"), None)
        self.decls = []
        self.lines: dict[str, list[str]] = {}
        for f in sorted((root / "Papers").rglob("*.lean")):
            rel = f.relative_to(root).as_posix()
            self.lines[rel] = f.read_text(encoding="utf-8").split("\n")
            self.decls.extend(self.leanparse.parse_file(f, rel=rel))
        self.by_name: dict[str, list] = defaultdict(list)
        for d in self.decls:
            if d.anonymous or not d.name:
                continue
            full = bare(d.full_name)
            parts = full.split(".")
            for k in range(1, len(parts) + 1):
                self.by_name[".".join(parts[-k:])].append(d)
        self._paperlib: dict[str, list] = {}
        self.row_labels: dict[tuple[str, str], list[str]] = defaultdict(list)

    # -- names --------------------------------------------------------------------------

    def resolve(self, name: str, modules: list[str]) -> tuple[str, object] | None:
        """A README name: one of this work's declarations, else one in a PaperLib module the row names."""
        name = bare(name.strip("`").strip())
        found = {id(d): d for d in self.by_name.get(name, [])}
        if len(found) == 1:
            return "work", next(iter(found.values()))
        for module in modules:
            if not module.startswith("PaperLib."):
                continue
            for d in self.paperlib_decls(module):
                full = bare(d.full_name)
                if full == name or full.endswith("." + name):
                    return "paperlib", d
        return None

    def paperlib_decls(self, module: str) -> list:
        if module in self._paperlib:
            return self._paperlib[module]
        out = []
        if self.paperlib_git and self.paperlib_rev:
            rel = module.replace(".", "/") + ".lean"
            have = subprocess.run(["git", "-C", str(self.paperlib_git), "cat-file", "-e", f"{self.paperlib_rev}^{{commit}}"],
                                  capture_output=True)
            if have.returncode != 0:
                subprocess.run(["git", "-C", str(self.paperlib_git), "fetch", "-q", "--depth", "1", "--filter=blob:none",
                                "origin", self.paperlib_rev], capture_output=True)
            got = subprocess.run(["git", "-C", str(self.paperlib_git), "show", f"{self.paperlib_rev}:{rel}"],
                                 capture_output=True)
            if got.returncode == 0:
                cache = HERE.parent / ".cache" / "paperlib"
                cache.mkdir(parents=True, exist_ok=True)
                tmp = cache / (self.paperlib_rev[:12] + "-" + hashlib.sha256(rel.encode()).hexdigest()[:12] + ".lean")
                tmp.write_bytes(got.stdout)
                out = self.leanparse.parse_file(tmp, rel=rel)
                self.lines["PL:" + rel] = got.stdout.decode("utf-8", "replace").split("\n")
                for d in out:
                    d.file = "PL:" + rel
        self._paperlib[module] = out
        return out

    # -- links --------------------------------------------------------------------------

    def links(self) -> tuple[dict, dict]:
        """`{item: {decl_key: (decl, role, method, origin, quote)}}` and counts.

        `quote` is GDM's own text that makes the link: the docstring's opening, the listing line or the
        table cell, so a reader sees why the declaration is there.
        """
        out: dict[tuple[str, str], dict] = defaultdict(dict)
        counts: dict[str, int] = defaultdict(int)

        def add(item, d, role, method, origin, quote):
            # A definition does not state a theorem: when GDM lists one beside a result, it is what the result uses.
            if role == "key" and d.is_definition and item[0] in STATEMENT_KINDS:
                role = "support"
                counts["key.definition_demoted"] += 1
            key = (origin, d.file, d.line)
            have = out[item].get(key)
            if have is None or (have[1] != "key" and role == "key"):
                out[item][key] = (d, role, method, origin, quote)

        table_rows = list(self.table_rows(counts))
        labels = self.label_map(table_rows)
        counts["tex_labels.mapped"] = len(labels)
        for d in self.decls:
            if not d.doc or d.anonymous or not d.name:
                continue
            key, mentioned = tags.leading_items(d.doc)
            head = tags.lead(d.doc)
            for m in LABEL_RE.finditer(head):
                item = labels.get(m.group(1))
                if item and not tags.blocked(head[:m.start()]) and item not in key:
                    key.append(item)
                    counts["docstring.key_by_tex_label"] += 1
            for m in LABEL_RE.finditer(d.doc):
                item = labels.get(m.group(1))
                if item and item not in key and item not in mentioned:
                    mentioned.append(item)
            for item in key:
                add(item, d, "key", "docstring label", "work", ("docstring", head))
                counts["docstring.key"] += 1
            for item in mentioned:
                add(item, d, "support", "docstring mention", "work", ("docstring", _around(d.doc, item)))
                counts["docstring.support"] += 1
        for item, d, role, where, quote in self.listings(labels):
            add(item, d, role, f"{where} listing", "work", (where, quote))
            counts[f"listing.{role}"] += 1
        for items, found, cell in table_rows:
            # A row that names one item says its declarations state it; a row naming several says only that
            # they formalize the group, so each declaration is a related link of each item.
            numbered = [i for i in tags.statements(cell) if i in items]
            role = "key" if len(numbered) <= 1 else "support"
            for origin, d in found:
                for item in items:
                    add(item, d, role if item[0] != tags.SECTION or len(items) == 1 else "support", "README table", origin,
                        ("README table", cell))
                    counts[f"table.{role}"] += 1
        return out, counts

    def items_in(self, text: str, labels: dict) -> tuple[list, list]:
        """`(stated, mentioned)` items a short text names, by number or by a mapped `\\label`."""
        stated, mentioned = [], []
        hits = [(k, n, s) for k, n, s, _e in tags.find(text, sections=True)]
        hits += [(*labels[m.group(1)], m.start()) for m in LABEL_RE.finditer(text) if m.group(1) in labels]
        for kind, num, start in sorted(hits, key=lambda h: h[2]):
            target = mentioned if tags.blocked(text[:start]) else stated
            if (kind, num) not in stated and (kind, num) not in mentioned:
                target.append((kind, num))
        return stated, mentioned

    def listings(self, labels: dict):
        """Links GDM writes in prose lists: `` `a` / `b` (Lemma 3.1) `` and `- Theorem 3.6 (...): `a`, `b` ``.

        Read from the README and the module docs. A group of names joined by `/`, `and` or `&` before a
        parenthesis takes the items in it; a list item whose head names items takes the names after its colon.
        One stated item makes key links; several, or a head that only mentions them, related links.
        """
        sources = [("README", self.readme)] + [("module doc", t) for t in self.texts()[1:]]
        group_re = re.compile(r"((?:`[^`\s]+`\s*(?:/|\band\b|&)\s*)*`[^`\s]+`)\s*\(((?:[^()]|\([^()]*\))*)\)")
        for where, text in sources:
            for para in note_paragraphs(text):
                if para.lstrip().startswith("|") and para.count("|") >= 4:
                    continue        # a table (joined onto one line), which table_rows reads row by row
                for m in group_re.finditer(para):
                    stated, mentioned = self.items_in(m.group(2), labels)
                    names = re.findall(r"`([^`\s]+)`", m.group(1))
                    for name in names:
                        got = self.resolve(name, [])
                        if not got or got[0] != "work":
                            continue
                        for item in stated:
                            yield (item, got[1], "key" if len([i for i in tags.statements(m.group(2)) if i in stated]) <= 1
                                   and item[0] != tags.SECTION else "support", where, m.group(0))
                        for item in mentioned:
                            yield item, got[1], "support", where, m.group(0)
                head, sep, tail = _split_colon(para)
                if not sep or len(head) > 220:
                    continue
                stated, mentioned = self.items_in(head, labels)
                numbered = [i for i in tags.statements(head) if i in stated]
                # An item the head names only by its TeX label (`` `\label{Example27}`: … ``) is stated too.
                printed = {(k, n) for k, n, _s, _e in tags.find(head, sections=True)}
                numbered += [i for i in stated if i[0] != tags.SECTION and i not in printed and i not in numbered]
                if not stated and not mentioned:
                    continue
                # Only a head that opens with the item's label says the names after it state that item;
                # `Iterated logarithm & Theorem 3.3: ...` lists what the theorem needs as well.
                # GDM often opens with the TeX label: `` `\label{thm 3.8}` (Theorem 3.7, lines 420–432): ``.
                lead_end = re.match(r"^[\s*_#`]*(?:\\label\{[^{}]*\}[`*\s]*)?\(?[\s*_`]*"
                                    r"(?:(?:Sub)?(?:[Ss]ection|Sec\.|§|Appendix)\s*[\w.]+\s*[,:;—–-]\s*)?(?:(?:Main|Key)\s+)?", head).end()
                first = [h for h in tags.find(head, sections=True) if h[2] >= lead_end]
                opens = bool(first) and first[0][2] == lead_end
                if not opens and LABEL_RE.match(head, re.match(r"^[\s*_#`]*", head).end()):
                    opens = labels.get(LABEL_RE.match(head, re.match(r"^[\s*_#`]*", head).end()).group(1)) in stated
                for name in re.findall(r"`([^`\s]+)`", tail):
                    got = self.resolve(name, [])
                    if not got or got[0] != "work":
                        continue
                    for item in stated:
                        yield (item, got[1], "key" if opens and len(numbered) == 1 and item[0] != tags.SECTION
                               and (item in numbered or item[0] == tags.EQUATION) else "support", where, para)
                    for item in mentioned:
                        yield item, got[1], "support", where, para

    def texts(self) -> list[str]:
        """Every docstring and module doc of the work, and its README: where GDM names labels beside numbers."""
        out = [self.readme]
        for rel, lines in self.lines.items():
            if rel.startswith("PL:"):
                continue
            out.extend(m.group(1) for m in re.finditer(r"/-[-!](.*?)-/", "\n".join(lines), re.S))
        return out

    def label_map(self, table_rows) -> dict[str, tuple[str, str]]:
        """`\\label{key}` -> the item whose printed number GDM writes beside it, by majority."""
        votes: dict[str, dict] = defaultdict(lambda: defaultdict(int))
        for text in self.texts():
            hits = tags.find(text, sections=True)
            for m in LABEL_RE.finditer(text):
                ls, le = m.start(), m.end()
                before = [(k, n) for k, n, s, e in hits if e <= ls and ls - e <= 40]
                after = [(k, n) for k, n, s, e in hits if s >= le and s - le <= 20]
                pick = before[-1] if before else (after[0] if after else None)
                if pick:
                    votes[m.group(1)][pick] += 1
        for items, found, _cell in table_rows:
            if len(items) != 1:
                continue
            for _origin, d in found:
                for m in LABEL_RE.finditer(tags.lead(d.doc or "")):
                    for item in items:
                        votes[m.group(1)][item] += 1
        out = {}
        for key, counted in votes.items():
            ranked = sorted(counted.items(), key=lambda kv: -kv[1])
            if len(ranked) == 1 or ranked[0][1] > ranked[1][1]:
                out[key] = ranked[0][0]
        return out

    def table_rows(self, counts):
        """`(items, [(origin, decl)])` for each README table row that names items and resolvable declarations."""
        for head, rows in md_tables(self.readme):
            low = [h.lower() for h in head]
            lean_cols = [i for i, h in enumerate(low) if "lean" in h or "declaration" in h]
            label_cols = [i for i, h in enumerate(low) if i not in lean_cols and re.search(
                r"paper|source|item|reference|result|statement|location|section|label", h)]
            mod_cols = [i for i, h in enumerate(low) if "module" in h]
            if not lean_cols or not label_cols:
                continue
            for row in rows:
                if len(row) <= max(lean_cols + label_cols):
                    continue
                cell = row[label_cols[0]]
                items = [(k, n) for k, n, s, _e in tags.find(cell, sections=True) if not tags._STOP.search(cell[:s])]
                for k, n in items:
                    self.row_labels[(k, n)].append(re.sub(r"\s+", " ", cell).strip())
                if not items:
                    continue
                modules = [m for i in mod_cols if i < len(row) for m in re.findall(r"`([^`]+)`", row[i])]
                found = []
                for col in lean_cols:
                    for name in re.findall(r"`([^`\s]+)`", row[col]):
                        got = self.resolve(name, modules)
                        if not got:
                            counts["table.unresolved"] += 1
                            continue
                        found.append(got)
                if found:
                    yield items, found, re.sub(r"\s+", " ", cell).strip()

    def notes(self) -> dict[tuple[str, str], list[str]]:
        out: dict[tuple[str, str], list[str]] = defaultdict(list)
        for name, body in sections(self.readme).items():
            if name not in NOTE_SECTIONS:
                continue
            for para in note_paragraphs(body):
                named = list(dict.fromkeys((k, n) for k, n, _s, _e in tags.find(para, sections=False)))
                # A paragraph naming many items is about the formalization as a whole, not about one of them.
                if len(named) > 3:
                    continue
                for item in named:
                    if para not in out[item]:
                        out[item].append(para)
        return out

    # -- one declaration ----------------------------------------------------------------

    def lean_end(self, d, role: str, origin: str) -> dict:
        lines = self.lines[d.file]
        start = d.line - 1
        code = self.snips.code_line_starts(lines)
        end = self.snips.declaration_end(lines, start, code)
        if d.is_definition:
            text = self.snips.definition_text(lines, start, code)
        else:
            text = self.snips.statement_text(lines, start, end)
        truncated = self.snips.MARKER in text
        if origin == "paperlib":
            uri, version = "https://github.com/google-deepmind/formal-papers", self.paperlib_rev
            href = f"{uri}/blob/{version}/{d.file[3:]}"
            module = d.file[3:-5].replace("/", ".")
        else:
            uri, version = f"https://github.com/{self.repo}", self.commit
            href = f"{uri}/blob/{version}/{self.path}/{d.file}"
            module = d.file[:-5].replace("/", ".")
        return {
            "type": "lean", "uri": uri, "version": version,
            "location": {"declaration": d.full_name, "module": module},
            "role": role,
            "extensions": {NS: {
                "declaration": {"id": d.full_name, "kind": d.kind},
                "snippet": {"text": text, "line": d.line, "truncated": truncated},
                "destination": {"resolution": "exact", "href": href, "fragment": f"L{d.line}-L{end}"},
            }},
        }


# ---------------------------------------------------------------------------- the paper

def csl_authors(names: list[str]) -> list[dict]:
    out = []
    for name in names:
        parts = name.strip().rsplit(" ", 1)
        out.append({"family": parts[-1], "given": parts[0]} if len(parts) == 2 else {"literal": name})
    return out


def latex_title(text: str) -> str:
    """A title as a reader sees it: TeX accents and braces resolved, `$...$` kept for the viewer's KaTeX."""
    accents = {"\\H{o}": "ő", "\\H o": "ő", "\\'e": "é", "\\'a": "á", "\\'i": "í", "\\'o": "ó", "\\'u": "ú",
               '\\"o': "ö", '\\"u': "ü", '\\"a': "ä", "\\`e": "è", "\\v{c}": "č", "\\v{s}": "š", "\\c{c}": "ç"}
    for k, v in accents.items():
        text = text.replace(k, v).replace("{" + v + "}", v)
    return re.sub(r"\{([^{}$]*)\}", r"\1", text).replace("\\&", "&").strip()


def plain_title(text: str) -> str:
    """A title for a bar that sets no mathematics: `$d$` is d, `$\\ell^2$` is ℓ^2."""
    def strip(m):
        body = m.group(1)
        for k, v in {"\\ell": "ℓ", "\\alpha": "α", "\\beta": "β", "\\gamma": "γ", "\\delta": "δ",
                     "\\epsilon": "ε", "\\varepsilon": "ε", "\\lambda": "λ", "\\mu": "μ", "\\pi": "π",
                     "\\sigma": "σ", "\\infty": "∞", "\\le": "≤", "\\ge": "≥", "\\times": "×",
                     "\\mathbb{R}": "ℝ", "\\mathbb{Z}": "ℤ", "\\mathbb{Q}": "ℚ", "\\mathbb{C}": "ℂ",
                     "\\mathbb{N}": "ℕ", "\\mathbb{F}": "𝔽"}.items():
            body = body.replace(k, v)
        return re.sub(r"\\[a-zA-Z]+\s*|[{}]", "", body)
    return re.sub(r"\$([^$]*)\$", strip, text).strip()


def pdf_info(pdf: Path) -> tuple[str, int, int]:
    data = pdf.read_bytes()
    out = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout
    pages = int(re.search(r"Pages:\s+(\d+)", out).group(1))
    return hashlib.sha256(data).hexdigest(), len(data), pages


def produce(args) -> dict:
    work = Work(args.work, args.repo, args.commit, args.path, args.fc, args.paperlib_git)
    src = work.meta["sources"][0]
    arxiv, version = str(src.get("arxiv")), str(src.get("arxiv_version") or "")
    m = re.fullmatch(r"(.+?)(v\d+)", arxiv)
    if m:
        arxiv, version = m.group(1), version or m.group(2)
    # Once GDM writes the whole identifier (`arxiv_version: "2104.12364v1"`): only its `vN` is the version.
    m = re.fullmatch(r".*?(v\d+)", version)
    version = m.group(1) if m else version
    if not version and args.version:
        version = args.version
    gdm_version = version
    correction = json.loads(args.versions.read_text())["works"].get(arxiv) if args.versions else None
    if correction:
        if correction["gdm"] != gdm_version:
            raise SystemExit(f"{arxiv}: data/versions.json says GDM names {correction['gdm']}, formalization.yaml says {gdm_version}")
        version = correction["show"]
    ident = f"{arxiv}{version}"
    source_id = f"arxiv-{ident}"
    sha, size, npages = pdf_info(args.pdf)
    title = latex_title(str(src.get("title", "")))
    authors = [str(a) for a in src.get("authors") or []]
    pdf_end = {
        "type": "pdf", "uri": f"https://arxiv.org/pdf/{ident}", "sha256": sha,
        "citation": {"id": source_id, "type": "article", "title": title, "author": csl_authors(authors),
                     "issued": {"date-parts": [[int(src["year"])]]} if src.get("year") else None,
                     "URL": f"https://arxiv.org/abs/{ident}"},
        "identifiers": {"arxiv": f"arXiv:{ident}"},
        "extensions": {NS: {"source_id": source_id, "bytes": size, "physical_page_count": npages}},
    }
    if pdf_end["citation"]["issued"] is None:
        del pdf_end["citation"]["issued"]

    links, counts = work.links()
    notes = work.notes()
    renamed = renumber(links, notes, work.row_labels, (correction or {}).get("printed", {}), counts)
    doc = locate.Document(pdflayout.layout(args.pdf))
    places = {item: doc.place(*item) for item in links}
    drop_boxed_elsewhere(links, places, counts)
    moved: dict = {}
    entry = json.loads(args.placements.read_text())["works"].get(arxiv) if args.placements else None
    if entry:
        if entry["pdf_sha256"] != sha or entry["gdm_commit"] != args.commit:
            raise SystemExit(f"{arxiv}: data/section-placements.json was read on another PDF or GDM commit")
        moved = apply_placements(links, places, doc, entry, counts)
    records, report_items = [], []
    for (kind, num), linked in sorted(links.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        place = places.get((kind, num))
        has_key = any(v[1] == "key" for v in linked.values())
        row = {"item": item_label((kind, num)), "key": sum(v[1] == "key" for v in linked.values()),
               "support": sum(v[1] == "support" for v in linked.values())}
        if not place or not place.boxes:
            row["placed"] = False
            report_items.append(row)
            continue
        row.update(placed=True, method=place.method, pages=sorted({b.page for b in place.boxes}))
        report_items.append(row)
        iid = item_ident((kind, num))
        label = item_label((kind, num))
        subject = []
        for n, box in enumerate(place.boxes):
            end = json.loads(json.dumps(pdf_end))
            end["location"] = {"page": box.page, "rect": box.rect}
            end["title"] = label if place.printed in (label, "") else f"{label} (printed {place.printed})"
            end["extensions"][NS]["region"] = f"{iid}@{n}"
            subject.append(end)
        note = list(notes.get((kind, num)) or [])
        rows_said = [r for r in dict.fromkeys(work.row_labels.get((kind, num), [])) if r.strip() != label]
        ordered = sorted(linked.items(), key=lambda kv: (kv[1][1] != "key", kv[1][0].file, kv[1][0].line))
        for key, (d, role, method, origin, (where, quote)) in ordered:
            placed_from = moved.get(((kind, num), key))
            rec = {"id": iid, "kind": kind.lower()}
            if has_key and kind != tags.SECTION:
                rec["status"] = "formalized"
            said = [f"GDM's {where} says: \u201c{_trim(quote)}\u201d"]
            if rows_said and method != "README table":
                said.append("GDM's correspondence table lists it as: " + "; ".join(rows_said) + ".")
            if note:
                said.append("GDM's formalization note" + ("s" if len(note) > 1 else "") + ": " + " ¶ ".join(note))
            if placed_from:
                said.append(f"GDM files it under {placed_from}; Claude agents placed it on this "
                            f"{'passage' if kind == PASSAGE else 'statement'}, and two more agents confirmed the placement.")
            gdm_label = renamed.get(((kind, num), key))
            if gdm_label:
                said.append(f"GDM calls it {gdm_label}; this PDF prints it as {label}.")
            if said:
                rec["note"] = " ".join(said)
            rec["subject"] = subject
            rec["object"] = [work.lean_end(d, role, origin)]
            rec["extensions"] = {NS: {
                "locator": {"physical": sorted({b.page for b in place.boxes})},
                "provenance": ({"actor": "agent", "method": f"GDM {method} under {placed_from}; placed on this "
                                f"{'passage' if kind == PASSAGE else 'statement'} by Claude agents, checked by two more "
                                f"({place.method})", "confirmed_by_human": False} if placed_from else
                               {"actor": "agent", "method": f"GDM {method} as {gdm_label}, which this PDF "
                                f"prints as {label} (Claude agents' reading, checked by two more; {place.method})",
                                "confirmed_by_human": False} if gdm_label else
                               {"actor": "tool", "method": f"GDM {method}; box by printed label ({place.method})",
                                "confirmed_by_human": False}),
            }}
            records.append(rec)

    out = args.out
    ann = out / "annotations"
    if ann.exists():
        subprocess.run(["rm", "-rf", str(ann)], check=True)
    by_section: dict[str, list[dict]] = defaultdict(list)
    for rec in records:
        num = rec["id"].split("-", 1)[1]
        sec = num.split(".")[0] if "." in num else ("eq" if rec["kind"] == "equation" else "items")
        sec = re.sub(r"[^0-9A-Za-z._-]", "-", sec) or "items"
        by_section[sec].append(rec)
    want: dict[str, dict] = {}
    for sec, recs in by_section.items():
        recs.sort(key=lambda r: (r["subject"][0]["location"]["page"], r["subject"][0]["location"]["rect"][1], r["id"]))
        for path, rec in zip(work.shards.layout(recs), recs):
            want[f"{sec}/{path}"] = rec
    if want:
        files = work.defaults.files(want, work.shards.defaults_folders(want))
        for rel, data in files.items():
            p = ann / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    version_note = (f" GDM labels this formalization arXiv {gdm_version}, but the statements and numbers it cites are "
                    f"those of {version}, which is the version shown here." if correction and version != gdm_version else "")
    if renamed:
        version_note += (" Where GDM numbers a statement differently from this PDF, it is boxed where the PDF prints "
                         "it, and its note gives GDM's number.")
    if moved:
        version_note += (" Where GDM files declarations under a whole section, Claude agents placed each on the "
                         "statement it formalizes and two more agents checked every placement; a declaration they did "
                         "not place stays on the section heading.")
    mod = next((d.file.split("/")[1] for d in work.decls if d.file.startswith("Papers/")), "")
    strip = next((bare(d.namespace) + "." for d in work.decls if d.namespace.startswith("Papers")), "")
    config = {
        "schema": "formal-companion/overlay-config", "schema_version": 1,
        "source_id": source_id,
        "title": f"{plain_title(title)} (arXiv:{ident}), linked to {args.repo}",
        "lede": ("Each numbered statement that Google DeepMind's Lean formalization names, boxed where the page "
                 "prints its label and linked to the declarations GDM's docstrings, module docs and README give for "
                 "it. A key declaration is one GDM says states the item; a box with no key declaration has only "
                 "declarations GDM lists with it. The links are GDM's own claims, unreviewed; the boxes are placed "
                 "automatically." + version_note),
        "back_link": {"href": "../../index.html", "text": "Back to the library"},
        "display": {"minimal": True, "strip_prefix": strip},
        "storage_key": f"gdm-{source_id}",
        "pdf": {"file_name": f"{source_id}.pdf", "cache_dir": ".lake/overlay-pdf",
                "route": f"/__overlay_pdf__/{source_id}.pdf", "remote": True},
        "site": {"output_root": "site", "index": "index.html", "mount": "pdf-overlay", "link_text": "Source overlay"},
        "build": {"commands": []},
        "serve": {"host": "127.0.0.1", "port": 8000},
    }
    if not strip:
        del config["display"]["strip_prefix"]
    (out / "pdf-overlay").mkdir(parents=True, exist_ok=True)
    (out / "pdf-overlay" / "overlay.config.json").write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    site = out / "site"
    site.mkdir(exist_ok=True)
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    (site / "index.html").write_text(f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{esc(title)}: GDM formalization overlay</title>
</head>
<body>
<h1>{esc(title)}</h1>
<p>{esc(", ".join(authors))}, arXiv:{esc(ident)}, with each numbered statement that
<a href="https://github.com/{args.repo}/tree/{args.commit}/{args.path}">{esc(args.repo)}/{esc(args.path)}</a>
formalizes linked to its Lean declarations.</p>
<p>The links are Google DeepMind's own claims, read from their docstrings, module docs and README; nobody has reviewed them here.{esc(version_note)}</p>
<!-- formal-companion-overlay-link -->
<p class="formal-companion-overlay-link"><a href="pdf-overlay/viewer/index.html">Source overlay</a></p>
<!-- /formal-companion-overlay-link -->
</body>
</html>
""")
    report = {
        "work": f"{args.repo}/{args.path}", "commit": args.commit, "arxiv": ident, "title": title,
        "pdf": {"sha256": sha, "bytes": size, "pages": npages}, "records": len(records),
        "items": report_items, "counts": dict(counts),
        "placed": sum(r["placed"] for r in report_items), "linked": len(report_items),
        "key_items": sum(1 for r in report_items if r["key"]),
        "key_items_placed": sum(1 for r in report_items if r["key"] and r["placed"]),
        "axioms": work.meta.get("status", {}).get("axioms"),
        "classification": (work.meta.get("classification") or {}).get("arxiv"),
        "license": src.get("license"),
    }
    if correction:
        report["version"] = {"gdm": gdm_version, "shown": version}
    if renamed:
        report["renumbered"] = dict(sorted({item_label(dst): v for (dst, _key), v in renamed.items()}.items()))
    if entry:
        report["placements"] = {k.split(".", 1)[1]: v for k, v in counts.items() if k.startswith("placement.")}
    (out / "produce-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("pdf", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--path", required=True)
    ap.add_argument("--fc", type=Path, required=True, help="formal-companion checkout")
    ap.add_argument("--paperlib-git", type=Path, help="a clone of google-deepmind/formal-papers")
    ap.add_argument("--version", help="the arXiv version, when formalization.yaml names none")
    ap.add_argument("--versions", type=Path, help="data/versions.json: papers whose version GDM names wrongly")
    ap.add_argument("--placements", type=Path, help="data/section-placements.json: section declarations Claude placed")
    args = ap.parse_args()
    report = produce(args)
    print(json.dumps({k: report[k] for k in ("arxiv", "records", "linked", "placed", "key_items", "key_items_placed")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

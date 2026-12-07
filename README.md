# GDM formal papers companion

Formal-companion overlays for papers that Google DeepMind formalized in Lean in the
[formal-papers](https://github.com/google-deepmind/formal-papers) repositories. Each overlay shows
the arXiv PDF with every numbered item that GDM's formalization names boxed on the page, and links
the box to the Lean declarations at GDM's pinned commit.

The links are GDM's own claims, read from three places in each work: a declaration's docstring when
it opens with the item's label, the README's correspondence table, and the declaration lists in the
module docs. Each link quotes the GDM text it comes from. A key declaration is one GDM gives for that
item alone; declarations GDM gives for several items at once, or only mentions, are related links.
Nobody has reviewed the links here.

A box is placed only where the PDF prints the item's label, its equation number or its section
heading. An item the PDF does not print, or prints twice over different statements, is left unplaced
and listed in the paper's `produce-report.json`. This happens most often when GDM numbered the paper
from a different arXiv version, or from its own build of the TeX source, than the one its
`formalization.yaml` names.

## Papers

`papers/<arXiv id>/` holds one companion per paper: `annotations/`, the `pdf-overlay/` that
formal-companion `c04f6c5` generated from them, the companion page `site/index.html`, and
`produce-report.json`. These 56 papers were drawn at random across GDM's years; `data/pilot.json`
lists them with the GDM repository commit each one is read at. No PDF is committed: the viewer
fetches it from arxiv.org and checks its sha256.

They are read in the [formal-companions](https://deicyde.github.io/formal-companions/) library.

## Papers PaperLib cites

`paperlib/<arXiv id>/` holds arXiv papers that GDM's shared library, PaperLib, cites rather than formalizes.
GDM's Literature Links annotations in formal-papers relate each one to PaperLib declarations, almost always as
a whole work. `scripts/paperlib.py` keeps only the numbered parts that GDM's own text names: the part an
annotation gives as its title or location, or a label that the annotation's note or a linked declaration's
docstring puts beside the paper's authors, as in "Towers (1986), Lemma 1.2". Those authors must be the
paper's, led by its first author, and a year, journal or arXiv id written with them must be the paper's too.
The parts are read at formal-papers `642cfe616` and listed with their GDM quotes in
`data/paperlib-items.json`: 706 parts of 328 papers. The 265 papers here are those whose latest arXiv
version prints at least one of the parts under GDM's label.

## Rebuilding

It needs Python 3.11+, git, poppler's `pdftohtml`, and a checkout of
[formal-companion](https://github.com/mathlib-initiative/formal-companion) at `c04f6c5`.

1. Clone each `google-deepmind/formal-papers-<period>` sparsely, as `fp-<period>`, with every work's
   `README.md`, `formalization.yaml` and `lake-manifest.json`, plus the whole folder of each work you
   build. `scripts/harvest.py` lists the works into `data/works.json`.
2. `scripts/fetch_pdfs.py <cache> 1308.3427v1 ...` fetches PDFs from arxiv.org, one every 15
   seconds as its robots.txt asks.
3. `scripts/batch.py data/pilot.json --repos <clones> --pdfs <cache> --fc <formal-companion>
   --paperlib-git <formal-papers clone> --jobs 4` runs `produce.py`, `cf overlay sync`,
   `cf overlay check` and the overlay's `build_site.py` for each paper.
4. For the papers PaperLib cites, with a sparse clone of formal-papers holding `annotations/` and
   `PaperLib/`: `scripts/paperlib.py extract <formal-papers> <formal-companion> data/paperlib-items.json`,
   fetch the arXiv ids it lists (without versions, so the latest is fetched), then
   `scripts/paperlib.py batch data/paperlib-items.json --pdfs <cache> --fc <formal-companion>
   --fp <formal-papers> --out paperlib --results data/paperlib-results.json`.

## Licence

Apache License 2.0 ([`LICENSE`](LICENSE)). The Lean snippets and quoted text come from Google
DeepMind's formal-papers repositories, also under Apache 2.0; see [`NOTICE`](NOTICE). The papers
belong to their authors and are not included.

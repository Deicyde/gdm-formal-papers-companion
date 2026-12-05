"""Every formalized work of the formal-papers-<period> repositories: id, arXiv version, title, licence, path.

Reads sparse clones of the period repositories, each with every work's README.md and formalization.yaml,
named fp-<period> in one folder; writes data/works.json.

    harvest.py <folder of fp-<period> clones> <formal-companion checkout>
"""
import json, re, subprocess, sys
from pathlib import Path

repos = Path(sys.argv[1])
fc = Path(sys.argv[2])
sys.path.insert(0, str(fc / "scripts"))
from adapters import yamlio  # noqa: E402

out = []
for clone in sorted(repos.glob("fp-*")):
    period = clone.name[3:]
    commit = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    for y in sorted(clone.glob("*/*/formalization.yaml")):
        work = y.parent
        rel = work.relative_to(clone).as_posix()
        try:
            meta = yamlio.load_yaml_text(y.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            out.append({"period": period, "path": rel, "error": str(e)[:120]})
            continue
        src = (meta.get("sources") or [{}])[0]
        readme = (work / "README.md").read_text(encoding="utf-8") if (work / "README.md").exists() else ""
        out.append({
            "period": period, "repo": f"google-deepmind/formal-papers-{period}", "commit": commit, "path": rel,
            "category": rel.split("/")[0], "arxiv": str(src.get("arxiv") or "") or None,
            "version": str(src.get("arxiv_version") or "") or None, "title": src.get("title"),
            "authors": src.get("authors"), "year": src.get("year"), "license": src.get("license"),
            "url": src.get("url"), "doi": src.get("doi"),
            "classes": (meta.get("classification") or {}).get("arxiv"),
            "axioms": (meta.get("status") or {}).get("axioms"),
            "tables": len(re.findall(r"^\|.*(?:Lean|Declaration).*\|\s*$", readme, re.M | re.I)),
        })
Path("data/works.json").write_text(json.dumps(out, ensure_ascii=False, indent=0) + "\n")
print(len(out), "works;", sum(1 for w in out if w.get("arxiv")), "with an arXiv id")

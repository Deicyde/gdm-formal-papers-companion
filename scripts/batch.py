"""Produce, sync, check and build the overlay of every work in a list whose PDF is cached.

    batch.py <works.json> --repos <period-repos dir> --pdfs <pdf cache> --fc <formal-companion checkout>
             --paperlib-git <formal-papers clone> [--out papers] [--results data/results.json] [--jobs N]
             [--versions data/versions.json] [--placements data/section-placements.json]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent


def slug(work: dict) -> str:
    return work["arxiv"].replace("/", "-")


def run(argv, cwd=None) -> tuple[int, str]:
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("works", type=Path)
    ap.add_argument("--repos", type=Path, required=True)
    ap.add_argument("--pdfs", type=Path, required=True)
    ap.add_argument("--fc", type=Path, required=True)
    ap.add_argument("--paperlib-git", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=HERE.parent / "papers")
    ap.add_argument("--results", type=Path, default=HERE.parent / "data" / "results.json")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--versions", type=Path, help="papers whose arXiv version GDM names wrongly, and the one to show")
    ap.add_argument("--placements", type=Path, help="section declarations Claude agents placed on statements")
    args = ap.parse_args()
    works = json.loads(args.works.read_text())
    shown = json.loads(args.versions.read_text())["works"] if args.versions else {}
    results = json.loads(args.results.read_text()) if args.results.exists() else {}
    cf = str(args.fc / "bin" / "cf")
    def one(work: dict) -> tuple[str, dict]:
        ident = work["arxiv"] + ((shown.get(work["arxiv"]) or {}).get("show") or work.get("version") or "")
        pdf = args.pdfs / f"{ident}.pdf"
        if not pdf.exists():
            return ident, {"status": "no pdf"}
        out = args.out / slug(work)
        t0 = time.time()
        code, log = run([sys.executable, str(HERE / "produce.py"), str(args.repos / f"fp-{work['period']}" / work["path"]),
                         str(pdf), str(out), "--repo", work["repo"], "--commit", work["commit"], "--path", work["path"],
                         "--fc", str(args.fc), "--paperlib-git", str(args.paperlib_git),
                         "--version", work.get("version") or ""]
                        + (["--versions", str(args.versions)] if args.versions else [])
                        + (["--placements", str(args.placements)] if args.placements else []))
        if code:
            print("FAIL produce", ident, log.splitlines()[-1] if log else "", flush=True)
            return ident, {"status": "produce failed", "log": log[-600:]}
        report = json.loads((out / "produce-report.json").read_text())
        row = {k: report[k] for k in ("records", "linked", "placed", "key_items", "key_items_placed")}
        row["slug"] = slug(work)
        if report["records"] == 0:
            row["status"] = "nothing placed"
            print("EMPTY", ident, row, flush=True)
            return ident, row
        for step in (["overlay", "sync", str(out)], ["overlay", "check", str(out)]):
            code, log = run([cf, *step])
            if code:
                row["status"] = f"{step[1]} failed"
                row["log"] = log[-600:]
                break
        else:
            code, log = run([sys.executable, "-I", "-B", "pdf-overlay/tools/build_site.py"], cwd=out)
            row["status"] = "ok" if code == 0 else "build_site failed"
            if code:
                row["log"] = log[-600:]
        row["seconds"] = round(time.time() - t0, 1)
        print(row["status"], ident, {k: row[k] for k in ("linked", "placed", "key_items", "key_items_placed")}, flush=True)
        return ident, row

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for ident, row in pool.map(one, works):
            results[ident] = row
    args.results.parent.mkdir(parents=True, exist_ok=True)
    args.results.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    ok = [r for r in results.values() if r.get("status") == "ok"]
    print(f"{len(ok)} ok of {len(results)}; key items placed "
          f"{sum(r['key_items_placed'] for r in ok)}/{sum(r['key_items'] for r in ok)} in the ok ones")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

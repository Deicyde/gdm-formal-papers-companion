"""Fetch arXiv PDFs into a cache, one request every 15 seconds (arxiv.org robots.txt: Crawl-delay 15).

    fetch_pdfs.py <cache dir> <id> ...      (2407.14091v1, or 2407.14091 for the latest version)
An id with no version is saved under the version arXiv names in the response (2407.14091v3.pdf).
A cached file whose first bytes are %PDF is not fetched again. Failures are listed in <cache>/failed.txt.
"""
import re, sys, time, urllib.request
from pathlib import Path

cache = Path(sys.argv[1]); cache.mkdir(parents=True, exist_ok=True)
DELAY, last = 15.0, 0.0
for ident in sys.argv[2:]:
    versioned = re.search(r"v\d+$", ident) is not None
    target = cache / f"{ident}.pdf"
    have = [target] if versioned else sorted(target.parent.glob(f"{Path(ident).name}v*.pdf"))
    if any(h.exists() and h.read_bytes()[:4] == b"%PDF" for h in have):
        continue
    wait = DELAY - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    last = time.time()
    req = urllib.request.Request(f"https://arxiv.org/pdf/{ident}", headers={"User-Agent": "formal-companion-overlay/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
            disposition = r.headers.get("content-disposition") or ""
            kind = r.headers.get("content-type")
        if data[:4] != b"%PDF":
            raise ValueError(f"not a PDF ({kind})")
        if not versioned:
            m = re.search(r"(v\d+)\.pdf", disposition)
            if not m:
                raise ValueError("arXiv named no version")
            target = cache / f"{ident}{m.group(1)}.pdf"
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".part"); tmp.write_bytes(data); tmp.rename(target)
        print("ok", target.relative_to(cache).as_posix()[:-4], len(data), flush=True)
    except Exception as e:  # noqa: BLE001
        with open(cache / "failed.txt", "a") as f:
            f.write(f"{ident}\t{e}\n")
        print("FAIL", ident, e, flush=True)

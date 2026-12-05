"""Fetch arXiv PDFs into a cache, one request every 15 seconds (arxiv.org robots.txt: Crawl-delay 15).

    fetch_pdfs.py <cache dir> <id-with-version> ...      (e.g. 2407.14091v1)
A cached file whose first bytes are %PDF is not fetched again. Failures are listed in <cache>/failed.txt.
"""
import sys, time, urllib.request
from pathlib import Path

cache = Path(sys.argv[1]); cache.mkdir(parents=True, exist_ok=True)
DELAY, last = 15.0, 0.0
for ident in sys.argv[2:]:
    target = cache / f"{ident}.pdf"
    if target.exists() and target.read_bytes()[:4] == b"%PDF":
        continue
    wait = DELAY - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    last = time.time()
    req = urllib.request.Request(f"https://arxiv.org/pdf/{ident}", headers={"User-Agent": "formal-companion-overlay/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
        if data[:4] != b"%PDF":
            raise ValueError(f"not a PDF ({r.headers.get('content-type')})")
        tmp = target.with_suffix(".part"); tmp.write_bytes(data); tmp.rename(target)
        print("ok", ident, len(data), flush=True)
    except Exception as e:  # noqa: BLE001
        with open(cache / "failed.txt", "a") as f:
            f.write(f"{ident}\t{e}\n")
        print("FAIL", ident, e, flush=True)

"""Runs the full perfectclone pipeline in its own process, so it can be timed out or cancelled."""
import json, sys
from pathlib import Path
from perfectclone.apis import collect
from perfectclone.crawl import crawl
from perfectclone.deep import deep_extract
from perfectclone.edit import localize
from perfectclone.intel import analyse
from perfectclone.mirror import mirror
from perfectclone.trackers import strip

def main(url: str, out: Path, max_pages: int):
    site, recorded, warnings = out / "site", [], []
    pages, assets, external, skipped = crawl(url, max_pages=max_pages, extract_dir=out / "extract", api_log=recorded)
    if not pages: raise SystemExit(f"No pages could be loaded: {skipped[:1]}")
    saved, fetched, failures = mirror(pages, assets, site)
    localize(site, url)
    steps = {"apis": lambda: collect(site, out / "apis", url, recorded),
             "deep": lambda: deep_extract([p["url"] for p in pages], out / "deep"),
             "intel": lambda: analyse(url, site, out / "deep", out / "intel")}
    results = {}
    for name, step in steps.items():
        try: results[name] = step()
        except Exception as e: warnings.append(f"{name}: {type(e).__name__}: {e}")
    strip(site)
    (out / "manifest.json").write_text(json.dumps({"source": url, "scope": "frontend capture only; no server source",
        "pages_saved": saved, "assets_fetched": fetched, "failures": failures, "skipped": skipped,
        "external_hosts": external, "warnings": warnings, **results}, indent=2, default=str))

if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]))

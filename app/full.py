"""Extraccion completa: encadena todos los extractores de URL en un solo trabajo."""
import asyncio, json

from fastapi import HTTPException

from . import main as m
from .analysis import analyze


async def extract_all(q: "m.Web"):
    from .v1 import run_clone
    try:
        for u in filter(None, (q.url, q.webhook)):
            await asyncio.to_thread(m.check_url, u)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))

    job = {}
    web_timeout = min(900, 60 + 50 * q.max_pages)
    steps = (
        ("web", "1/3 Paginas, recursos, source maps, capturas y repos enlazados",
         lambda: m.extract(q.url, q.max_pages), web_timeout),
        ("clon", "2/3 Espejo, APIs, extraccion profunda e inteligencia",
         lambda: run_clone(q.url, q.max_pages), 900),
    )

    def progress(text):
        m.db.execute("update jobs set report=? where id=? and status='running'",
                     (json.dumps({"stage": text}), job["id"]))
        m.db.commit()

    async def work():
        files, report, total, ok = {}, {"start_url": q.url, "extractors": {}, "skipped_by_size": []}, 0, 0
        for name, label, fn, limit in steps:
            progress(label)
            try:
                got, sub = await asyncio.wait_for(fn(), limit)
            except (Exception, SystemExit) as e:
                report["extractors"][name] = {"status": "error", "error": f"{type(e).__name__}: {e}"[:400]}
                continue
            ok += 1
            for path, data in got.items():
                if total + len(data) > 2 * m.MAX_TOTAL:
                    report["skipped_by_size"].append(f"{name}/{path}")
                    continue
                total += len(data)
                files[f"{name}/{path}"] = data
            report["extractors"][name] = {"status": "ok", "files": len(got), "report": sub}
        if not ok:
            raise RuntimeError(" | ".join(v["error"] for v in report["extractors"].values()))
        progress("3/3 Analisis del codigo recuperado")
        try:
            report["analysis"] = await asyncio.to_thread(analyze, files)
        except Exception as e:
            report["analysis"] = {"error": type(e).__name__}
        return files, report

    res = m.start(q.url.split("?")[0], work, q.webhook, web_timeout + 900 + 120)
    job["id"] = res["id"]
    return res

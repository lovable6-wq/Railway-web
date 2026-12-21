import asyncio, io, json, os, signal, sys, tempfile, zipfile
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from . import main as m
from .analysis import TECH, analyze
from .full import extract_all
from .detect import diagnose
from . import preview

router = APIRouter(prefix="/api/v1")
guard = [Depends(m.auth)]
for path, fn in (("/extract", m.web), ("/inspect", m.web), ("/repositories/import", m.github), ("/source/analyze", m.upload)):
    router.add_api_route(path, fn, methods=["POST"], dependencies=guard)
router.add_api_route("/extract-all", extract_all, methods=["POST"], dependencies=guard)
router.add_api_route("/jobs", m.history, dependencies=guard)
router.add_api_route("/jobs/{job}", m.result, dependencies=guard)
router.add_api_route("/jobs/{job}/download", m.download, dependencies=guard)
router.add_api_route("/health", m.health)

def load(job: str) -> dict:
    with zipfile.ZipFile(io.BytesIO(m.download(job).body)) as z:
        return {n[6:]: z.read(n) for n in z.namelist() if n.startswith("files/")}

@router.get("/jobs/{job}/results", dependencies=guard)
def results(job: str):
    files = load(job)
    report = m.result(job)["report"]
    return {"report": report, "analysis": analyze(files), "diagnostics": diagnose(files, report or {}),
            "files": [{"path": n, "bytes": len(d)} for n, d in files.items()]}

@router.get("/jobs/{job}/files", dependencies=guard)
def view(job: str, path: str):
    data = load(job).get(path)
    if data is None: raise HTTPException(404, "no such file")
    if b"\0" in data[:2000]: return {"binary": True, "text": ""}
    return {"binary": False, "text": data[:200_000].decode(errors="replace")}

@router.post("/jobs/{job}/preview", dependencies=guard)
def make_preview(job: str):
    return preview.create(job, load(job))

router.include_router(preview.admin, dependencies=guard)

@router.post("/jobs/{job}/cancel", dependencies=guard)
def cancel(job: str):
    t = next((t for t in m.tasks if t.get_name() == job), None)
    if not t: raise HTTPException(404, "job is not active")
    t.get_loop().call_soon_threadsafe(t.cancel)
    m.db.execute("update jobs set status='cancelled' where id=?", (job,)); m.db.commit()
    return {"id": job, "status": "cancelled"}

@router.get("/projects", dependencies=guard)
def projects():
    out = {}
    for j in m.history(): out.setdefault(j["target"], []).append(j)
    return [{"id": k, "jobs": v} for k, v in out.items()]

@router.get("/technologies", dependencies=guard)
def technologies(): return sorted(set(TECH.values()))

@router.get("/docs", include_in_schema=False)
def docs(): return RedirectResponse("/docs")

async def run_clone(url: str, max_pages: int):
    with tempfile.TemporaryDirectory() as tmp:
        env = {k: v for k, v in os.environ.items() if k != "API_KEY" and not k.endswith("_TOKEN")}
        env["EGRESS_PROXY"] = m.state["proxy"]
        p = await asyncio.create_subprocess_exec(sys.executable, "-m", "app.clone_runner", url, tmp, str(max_pages),
            cwd=str(Path(__file__).parent.parent), env=env, stderr=asyncio.subprocess.PIPE, start_new_session=True)
        try:
            _, err = await p.communicate()
        finally:
            if p.returncode is None:
                if os.name == "posix": os.killpg(p.pid, signal.SIGKILL)
                else: p.kill()
        if p.returncode: raise RuntimeError(err.decode(errors="replace")[-400:])
        files, total, skipped = {}, 0, []
        for f in sorted(Path(tmp).rglob("*")):
            if not f.is_file() or f.is_symlink(): continue
            name, size = f.relative_to(tmp).as_posix(), f.stat().st_size
            if size > m.MAX_FILE * 4 or total + size > m.MAX_TOTAL: skipped.append(name); continue
            total += size; files[name] = m.redact(f.read_bytes())
        report = json.loads(m.redact(files.get("manifest.json", b"{}")))
        report["skipped_by_size"] = skipped
        return files, report

@router.post("/clone", dependencies=guard)
@router.post("/reconstruct", dependencies=guard)
async def clone(q: m.Web):
    try:
        for u in filter(None, (q.url, q.webhook)): await asyncio.to_thread(m.check_url, u)
    except (ValueError, OSError) as e: raise HTTPException(400, str(e))
    return m.start(q.url.split("?")[0], lambda: run_clone(q.url, q.max_pages), q.webhook, 900)

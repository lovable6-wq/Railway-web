import asyncio, hashlib, hmac, json, os, re, secrets, sqlite3, tempfile, time, urllib.robotparser, uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from playwright.async_api import async_playwright
from pydantic import BaseModel, Field
from .core import (MAX_FILE, MAX_TOTAL, NOT_A_PAGE, analyze_source, check_url,
                    find_repo_links, pack, proxy, redact, same_site_links)
from . import preview
from .sourcemaps import decode_data_uri, recover_source_map

API_KEY = os.environ["API_KEY"]
MAX_PAGES_LIMIT, MAX_CONCURRENT, MAX_QUEUE = 100, 2, 20
def open_db():
    """Usa DB_PATH; si el hosting no permite escribir ahi, usa la carpeta temporal."""
    for path in (os.getenv("DB_PATH") or "data.db", os.path.join(tempfile.gettempdir(), "extractor.db")):
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            con = sqlite3.connect(path, check_same_thread=False)
            con.execute("create table if not exists probe(x)")
            return con
        except (OSError, sqlite3.Error) as e:
            print(f"base de datos no disponible en {path}: {e}")
    raise RuntimeError("no hay ninguna ruta escribible para la base de datos")

db = open_db()
db.execute("create table if not exists jobs(id text primary key, t real, target text, status text, report text, zip blob)")
db.execute("update jobs set status='error', report='{\"error\":\"server restarted\"}' where status in ('queued','running')")
db.commit()
slots, tasks, hits, state = asyncio.Semaphore(MAX_CONCURRENT), set(), {}, {}

@asynccontextmanager
async def life(app):
    server = await asyncio.start_server(proxy, "127.0.0.1", 0)
    state["proxy"] = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    async with async_playwright() as p:
        state["browser"] = await p.chromium.launch(
            proxy={"server": state["proxy"], "bypass": "<-loopback>"},
            args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
        janitor = asyncio.create_task(preview.janitor())
        yield
        janitor.cancel()
    server.close()

app = FastAPI(title="Source Extractor API", lifespan=life)
ORIGINS = [o.strip().rstrip("/") for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
if ORIGINS:
    app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST"],
                       allow_headers=["x-api-key", "content-type"])

def auth(request: Request, x_api_key: str = Header("")):
    ip, now = request.client.host, time.time()
    hits[ip] = [t for t in hits.get(ip, []) if now - t < 60] + [now]
    if len(hits[ip]) > 120: raise HTTPException(429, "rate limit: 120 requests per minute")
    if not secrets.compare_digest(x_api_key.encode(), API_KEY.encode()): raise HTTPException(401, "bad API key")

async def fetch_github_zip(repo: str, ref: str = "") -> bytes:
    head = {"Authorization": f"Bearer {t}"} if (t := os.getenv("GITHUB_TOKEN")) else {}
    async with httpx.AsyncClient(follow_redirects=True, timeout=60, headers=head) as c:
        async with c.stream("GET", f"https://api.github.com/repos/{repo}/zipball/{ref}") as r:
            r.raise_for_status(); buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_TOTAL: raise ValueError("repository archive exceeds 60 MB")
    return bytes(buf)

async def fetch_gitlab_zip(repo: str, ref: str = "") -> bytes:
    from urllib.parse import quote
    head = {"PRIVATE-TOKEN": t} if (t := os.getenv("GITLAB_TOKEN")) else {}
    async with httpx.AsyncClient(follow_redirects=True, timeout=60, headers=head) as c:
        r = await c.get(f"https://gitlab.com/api/v4/projects/{quote(repo, safe='')}/repository/archive.zip",
                         params={"sha": ref} if ref else {})
        r.raise_for_status()
        if len(r.content) > MAX_TOTAL: raise ValueError("repository archive exceeds 60 MB")
        return r.content

async def fetch_bitbucket_zip(repo: str, ref: str = "") -> bytes:
    head = {"Authorization": f"Bearer {t}"} if (t := os.getenv("BITBUCKET_TOKEN")) else {}
    async with httpx.AsyncClient(follow_redirects=True, timeout=60, headers=head) as c:
        async with c.stream("GET", f"https://bitbucket.org/{repo}/get/{ref or 'HEAD'}.zip") as r:
            r.raise_for_status(); buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_TOTAL: raise ValueError("repository archive exceeds 60 MB")
    return bytes(buf)

async def fetch_repo_zip(host: str, repo: str, ref: str = "") -> bytes:
    if host == "bitbucket": return await fetch_bitbucket_zip(repo, ref)
    return await (fetch_github_zip(repo, ref) if host == "github" else fetch_gitlab_zip(repo, ref))

PAGE_JS = """() => ({
  forms: [...document.forms].map(f => ({action: f.action, method: f.method, fields: [...f.elements].map(e => e.name).filter(Boolean)})),
  buttons: [...document.querySelectorAll('button')].map(b => b.innerText.trim()).filter(Boolean),
  links: [...new Set([...document.links].map(a => a.href))],
  meta: [...document.querySelectorAll('meta[name],meta[property]')].map(m => [m.name || m.getAttribute('property'), m.content]),
  tech: Object.entries({Next: !!window.__NEXT_DATA__ || !!window.next, Nuxt: !!window.__NUXT__,
    React: [...document.querySelectorAll('body *')].some(e => Object.keys(e).some(k => k.startsWith('__react'))),
    Vue: !!window.__VUE__, Angular: !!document.querySelector('[ng-version]'),
    Svelte: !!document.querySelector('[class*=svelte-]')}).filter(x => x[1]).map(x => x[0])})"""

async def _recover_map(ctx, map_ref, bundle_url, host, files, total, page_report):
    """Recover only source text embedded in an explicitly referenced public map."""
    try:
        if map_ref.startswith("data:"):
            blob = decode_data_uri(map_ref)
            map_url = "inline:data-source-map"
        else:
            map_url = urljoin(bundle_url, map_ref)
            # Keep source-map retrieval on the same public host as the bundle.
            if urlsplit(map_url).hostname != host:
                page_report["errors"].append("source map on a different host was skipped")
                return total
            response = await ctx.request.get(map_url, timeout=15000)
            if not response.ok:
                page_report["errors"].append(f"source map unavailable: HTTP {response.status}")
                return total
            blob = await response.body()
            if len(blob) > MAX_FILE:
                page_report["errors"].append("source map skipped: size limit")
                return total
            save_key = f"_source_maps/{host}/{hashlib.sha1(map_url.encode()).hexdigest()[:12]}.map"
            if total + len(blob) <= MAX_TOTAL:
                files[save_key] = redact(blob); total += len(blob)
        recovered, info = recover_source_map(blob, host, bundle_url, MAX_FILE, MAX_TOTAL-total)
        for name, data in recovered.items():
            if total + len(data) > MAX_TOTAL:
                info["skipped_by_size"] = info.get("skipped_by_size", 0) + 1
                continue
            files[name] = redact(data); total += len(data)
        page_report["source_maps"].append({"url": map_url, **info})
    except Exception as e:
        page_report["errors"].append(f"source map recovery: {type(e).__name__}")
    return total

# Scrolling and expanding collapsed sections trigger the lazy-loaded scripts, images and fonts
# that perfectclone-style mirrors also rely on surfacing through the browser's own response log.
async def _crawl_page(ctx, url, files, total, top_report, want_extras):
    """One rendered page: its metadata, every network response, and (page 1 only) the
    linked-repo and leak scans, which are site-wide rather than per-page."""
    page, seen_resp, js_errors, failed = await ctx.new_page(), [], [], []
    page.on("response", lambda r: seen_resp.append(r))
    page.on("pageerror", lambda e: js_errors.append(str(e)[:300]) if len(js_errors) < 50 else None)
    page.on("console", lambda c: js_errors.append("console.error: " + c.text[:300]) if c.type == "error" and len(js_errors) < 50 else None)
    page.on("requestfailed", lambda r: failed.append({"url": r.url.split("?")[0], "type": r.resource_type, "error": (r.failure or "")[:100]}) if len(failed) < 100 else None)
    try:
        await page.goto(url, wait_until="load", timeout=45000)
        for _ in range(6):
            await page.mouse.wheel(0, 1500); await page.wait_for_timeout(400)
        for el in (await page.query_selector_all("summary, [aria-expanded=false]:not([type=submit]):not(a)"))[:20]:
            try:
                if not await el.evaluate("e => !!e.closest('form')"): await el.click(timeout=1000)
            except Exception: pass
        page_report = {"url": page.url, "title": await page.title(), "network": [], "errors": [], "source_maps": []}
        page_report["page"] = await page.evaluate(PAGE_JS)
        page_report["js_errors"], page_report["failed_requests"] = js_errors, failed

        def save(u, data):
            nonlocal total
            if len(data) > MAX_FILE or total + len(data) > MAX_TOTAL:
                page_report["errors"].append(f"skipped (size limit): {u}"); return
            s = urlsplit(u)
            stem = re.sub(r"[^\w.\-/]", "_", s.path.strip("/"))[-120:].replace("..", "_") or "index.html"
            total += len(data)
            files[f"{s.hostname}/{hashlib.sha1(u.encode()).hexdigest()[:6]}/{stem}"] = redact(data)

        save(page.url + "#rendered", (await page.content()).encode())
        for r in seen_resp[:400]:
            kind = r.request.resource_type
            clean = r.url.split("?")[0]
            page_report["network"].append({"method": r.request.method, "status": r.status, "type": kind, "url": clean})
            try:
                body = await asyncio.wait_for(r.body(), 10)
                save(r.url, body)
                if kind in ("script", "stylesheet"):
                    m = re.search(rb"sourceMappingURL\s*=\s*([^\s*]+)", body[-2000000:])
                    header_map = r.headers.get("sourcemap") or r.headers.get("x-sourcemap")
                    map_ref = (m.group(1).decode("utf-8", "replace").strip("\"'" ) if m else header_map)
                    if map_ref:
                        total = await _recover_map(ctx, map_ref, r.url, urlsplit(r.url).hostname or "unknown", files, total, page_report)
            except Exception as e:
                page_report["errors"].append(f"{clean}: {type(e).__name__}")

        if want_extras:
            scan_text = (await page.content()) + "\n" + "\n".join(page_report["page"]["links"])
            for c in find_repo_links(scan_text):
                entry = dict(c)
                try:
                    blob = await fetch_repo_zip(c["host"], c["repo"])
                    rfiles, rreport = await asyncio.to_thread(analyze_source, blob)
                    for name, data in rfiles.items():
                        if total + len(data) > MAX_TOTAL:
                            top_report["errors"].append(f"linked repo {c['repo']}: stopped (size limit)"); break
                        total += len(data)
                        files[f"_repo/{c['host']}_{c['repo'].replace('/', '_')}/{name}"] = data
                    entry.update(status="imported", files=len(rfiles), routes=rreport["routes"][:50],
                                  dependencies=rreport["dependencies"], env_names=rreport["env_names"])
                except Exception as e:
                    entry.update(status="not accessible", error=f"{type(e).__name__}: {e}"[:200])
                top_report["linked_repos"].append(entry)

        shot = await page.screenshot(full_page=True, timeout=20000)
        files[f"_screenshots/{hashlib.sha1(page.url.encode()).hexdigest()[:10]}.png"] = shot
        return page_report, page_report["page"]["links"], total
    finally:
        await page.close()

async def _robots_allows(ctx, start_url):
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = await ctx.request.get(urljoin(start_url, "/robots.txt"), timeout=8000)
        rp.parse((await r.text()).splitlines() if r.ok else [])
    except Exception:
        rp.parse([])
    return lambda u: rp.can_fetch("*", u)

async def extract(url, max_pages=1):
    ctx = await state["browser"].new_context(service_workers="block")
    try:
        allowed = await _robots_allows(ctx, url)
        files, total, queue, seen, pages = {}, 0, [url], set(), []
        report = {"start_url": url, "pages": [], "errors": [], "linked_repos": [], "skipped_by_robots": []}
        while queue and len(pages) < max_pages:
            u = queue.pop(0)
            if u in seen: continue
            seen.add(u)
            if not allowed(u):
                report["skipped_by_robots"].append(u); continue
            try:
                page_report, links, total = await _crawl_page(ctx, u, files, total, report, want_extras=not pages)
            except Exception as e:
                report["errors"].append(f"{u}: {type(e).__name__}: {e}"); continue
            pages.append(page_report)
            for l in same_site_links(links, url):
                if l not in seen and l not in queue and not NOT_A_PAGE.search(urlsplit(l).path):
                    queue.append(l)
        report["pages"] = pages
        report["files"] = list(files)
        report["source_scope"] = "Captured browser-visible frontend resources. Private server code is not exposed by a website URL; import a repository or upload its source ZIP to analyze it."
        return files, report
    finally:
        await ctx.close()

async def run(job, work, hook, timeout):
    async with slots:
        db.execute("update jobs set status='running' where id=?", (job,)); db.commit()
        try:
            files, report = await asyncio.wait_for(work(), timeout)
            status, blob = "done", pack(files, report)
        except Exception as e:
            status, report, blob = "error", {"error": f"{type(e).__name__}: {e}"[:500]}, None
        db.execute("update jobs set status=?, report=?, zip=? where id=?", (status, json.dumps(report), blob, job)); db.commit()
    if hook:
        body = json.dumps({"id": job, "status": status}).encode()
        sig = hmac.new(API_KEY.encode(), body, "sha256").hexdigest()
        try:
            async with httpx.AsyncClient(proxy=state["proxy"], timeout=10) as c:
                await c.post(hook, content=body, headers={"X-Signature": sig, "Content-Type": "application/json"})
        except httpx.HTTPError as e: print("webhook failed", job, type(e).__name__)

def start(target, work, hook=None, timeout=180):
    if len(tasks) >= MAX_QUEUE: raise HTTPException(429, "queue is full")
    job = uuid.uuid4().hex
    db.execute("insert into jobs(id,t,target,status) values(?,?,?,'queued')", (job, time.time(), target)); db.commit()
    t = asyncio.create_task(run(job, work, hook, timeout), name=job); tasks.add(t); t.add_done_callback(tasks.discard)
    return {"id": job, "status": "queued"}

class Web(BaseModel):
    url: str
    max_pages: int = Field(1, ge=1, le=MAX_PAGES_LIMIT, description="Follow same-site links breadth-first, up to this many pages.")
    webhook: str | None = None

class Repo(BaseModel):
    repo: str
    ref: str = ""
    host: str = "github"

@app.post("/api/extract", dependencies=[Depends(auth)])
async def web(q: Web):
    try:
        for u in filter(None, (q.url, q.webhook)): await asyncio.to_thread(check_url, u)
    except (ValueError, OSError) as e: raise HTTPException(400, str(e))
    timeout = min(900, 60 + 50 * q.max_pages)
    return start(q.url.split("?")[0], lambda: extract(q.url, q.max_pages), q.webhook, timeout)

@app.post("/api/github", dependencies=[Depends(auth)])
async def github(q: Repo):
    if q.host not in ("github", "gitlab", "bitbucket"): raise HTTPException(400, "host must be github, gitlab or bitbucket")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", q.repo) or not re.fullmatch(r"[\w./-]*", q.ref) or ".." in q.repo + q.ref:
        raise HTTPException(400, "use owner/name (or group/project) and a plain branch, tag or commit")
    async def work():
        return await asyncio.to_thread(analyze_source, await fetch_repo_zip(q.host, q.repo, q.ref))
    return start(f"{q.host}:{q.repo}", work)

@app.post("/api/upload", dependencies=[Depends(auth)])
async def upload(file: UploadFile):
    blob = await file.read(MAX_TOTAL + 1)
    if len(blob) > MAX_TOTAL: raise HTTPException(413, "ZIP exceeds 60 MB")
    return start(file.filename or "upload.zip", lambda: asyncio.to_thread(analyze_source, blob))

@app.get("/api/jobs", dependencies=[Depends(auth)])
def history():
    return [dict(zip(("id", "created", "target", "status"), r)) for r in db.execute("select id,t,target,status from jobs order by t desc limit 50")]

@app.get("/api/jobs/{job}", dependencies=[Depends(auth)])
def result(job: str):
    r = db.execute("select status,report from jobs where id=?", (job,)).fetchone()
    if not r: raise HTTPException(404, "no such job")
    return {"status": r[0], "report": json.loads(r[1]) if r[1] else None}

@app.get("/api/jobs/{job}/zip", dependencies=[Depends(auth)])
def download(job: str):
    r = db.execute("select zip from jobs where id=?", (job,)).fetchone()
    if not r or not r[0]: raise HTTPException(404, "no export for this job")
    return Response(r[0], media_type="application/zip", headers={"Content-Disposition": f"attachment; filename={job}.zip"})

@app.get("/api/settings", dependencies=[Depends(auth)])
def settings():
    return {"github_token_configured": bool(os.getenv("GITHUB_TOKEN")),
            "gitlab_token_configured": bool(os.getenv("GITLAB_TOKEN")),
            "max_concurrent_jobs": MAX_CONCURRENT, "max_queued_jobs": MAX_QUEUE,
            "max_pages_per_extraction": MAX_PAGES_LIMIT,
            "max_file_bytes": MAX_FILE, "max_total_bytes_per_job": MAX_TOTAL,
            "endpoints": ["POST /api/extract", "POST /api/github", "POST /api/upload",
                           "GET /api/jobs", "GET /api/jobs/{id}", "GET /api/jobs/{id}/zip",
                           "GET /api/settings", "GET /health", "GET /docs"]}

@app.get("/health")
def health(): return {"ok": state["browser"].is_connected()}

@app.get("/")
def home(): return FileResponse(Path(__file__).with_name("index.html"))

from .v1 import router  # noqa: E402  (needs the objects defined above)
app.include_router(router)
app.include_router(preview.public)
from .integrations import router as integrations_router  # noqa: E402
app.include_router(integrations_router)

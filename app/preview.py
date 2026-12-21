"""Previews temporales: sirve una copia extraida en /p/<id>/ durante 10 minutos y la borra al vencer."""
import asyncio, mimetypes, os, re, secrets, shutil, tempfile, time
from pathlib import Path
from urllib.parse import unquote
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from . import main as m

TTL = int(os.getenv("PREVIEW_TTL", "600"))
ROOT = Path(os.getenv("PREVIEW_DIR") or Path(tempfile.gettempdir()) / "previews")
ID = re.compile(r"[A-Za-z0-9_-]{16,40}")
router = APIRouter()
meta: dict[str, dict] = {}   # id -> {expires, source}

def base_url(request: Request) -> str:
    dom = os.getenv("RAILWAY_PUBLIC_DOMAIN")
    if dom: return f"https://{dom}"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{host}"

def create(files: dict[str, bytes], source: str) -> dict:
    site = {n[5:]: d for n, d in files.items() if n.startswith("site/")}
    if not any(n.endswith((".html", ".htm")) for n in site):
        raise RuntimeError("la extraccion no produjo paginas HTML para previsualizar")
    if sum(1 for k in meta if alive(k)) >= MAX_ACTIVE:
        raise RuntimeError("demasiadas previews activas; espera a que expire alguna")
    pid = secrets.token_urlsafe(16)
    d = ROOT / pid
    for name, data in site.items():
        p = (d / name).resolve()
        if d.resolve() not in p.parents: continue
        p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
    meta[pid] = {"expires": time.time() + TTL, "source": source}
    (d / ".expires").write_text(str(meta[pid]["expires"]))
    return {"id": pid, "path": f"/p/{pid}/", "expires_at": meta[pid]["expires"], "ttl": TTL, "files": len(site)}

MAX_ACTIVE = int(os.getenv("PREVIEW_MAX_ACTIVE", "50"))
ATTR = re.compile(r"""((?:src|href|action|poster|data-src|data-href)\s*=\s*["'])/(?!/|p/)""", re.I)
CSSURL = re.compile(r"""(url\(\s*["']?)/(?!/|p/)""", re.I)

def rewrite(text: str, pid: str, html: bool) -> str:
    """Prefija con /p/<id>/ las rutas absolutas del sitio para que cada preview sea independiente."""
    pre = f"/p/{pid}/"
    text = CSSURL.sub(lambda m: m.group(1) + pre, text)
    return ATTR.sub(lambda m: m.group(1) + pre, text) if html else text

def alive(pid: str) -> bool:
    e = meta.get(pid, {}).get("expires")
    if e is None:
        f = ROOT / pid / ".expires"
        if ID.fullmatch(pid) and f.is_file():
            e = float(f.read_text()); meta[pid] = {"expires": e, "source": ""}
    return bool(e and e > time.time())

def sweep():
    now = time.time()
    if not ROOT.exists(): return
    for d in ROOT.iterdir():
        try: e = float((d / ".expires").read_text())
        except (OSError, ValueError): e = 0
        if e <= now:
            shutil.rmtree(d, ignore_errors=True); meta.pop(d.name, None)

async def janitor():
    while True:
        try: await asyncio.to_thread(sweep)
        except Exception as ex: print("preview sweep failed", ex)
        await asyncio.sleep(10)

BANNER = """<div id="__pv" style="all:initial;position:fixed;z-index:2147483647;right:10px;bottom:10px;font:13px system-ui,sans-serif;background:#111c;color:#fff;border:1px solid #fff4;border-radius:12px;padding:8px 10px;display:flex;gap:8px;align-items:center;backdrop-filter:blur(6px)"><span>Preview temporal · expira en <b id="__pvt">--:--</b></span><button id="__pvc" style="all:initial;font:600 12px system-ui;background:#67e6ed;color:#000;border-radius:8px;padding:5px 9px;cursor:pointer">Copiar enlace</button></div>
<script>(function(){var end=%d*1000,u=location.origin+"/p/%s/",t=document.getElementById("__pvt"),b=document.getElementById("__pvc");
function tick(){var s=Math.max(0,Math.round((end-Date.now())/1000));t.textContent=Math.floor(s/60)+":"+String(s%%60).padStart(2,"0");if(!s)location.reload()}
tick();setInterval(tick,1000);b.onclick=function(){function done(){b.textContent="Copiado";setTimeout(function(){b.textContent="Copiar enlace"},1500)}function old(){var i=document.createElement("input");i.value=u;document.body.appendChild(i);i.select();document.execCommand("copy");i.remove();done()}navigator.clipboard?navigator.clipboard.writeText(u).then(done,old):old()}})();</script>"""

GONE = "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Preview expirada</title><body style='font:16px system-ui;background:#080a13;color:#fff;display:grid;place-items:center;min-height:100vh;margin:0;text-align:center'><div><h1>Esta preview expiro</h1><p>Los enlaces temporales duran 10 minutos y se eliminan automaticamente.</p></div>"

def serve(pid: str, rel: str, request: Request):
    if not ID.fullmatch(pid) or not alive(pid):
        return HTMLResponse(GONE, 410, headers={"Cache-Control": "no-store"})
    root = (ROOT / pid).resolve()
    rel = unquote(rel).lstrip("/")
    cands = [rel] if rel and Path(rel).suffix else [rel + "/index.html" if rel else "index.html", rel + ".html", rel]
    if rel and Path(rel).suffix: cands.append(rel.rstrip("/") + "/index.html")
    f = None
    for c in cands:
        p = (root / c).resolve()
        if p.is_file() and root in p.parents and p.name != ".expires": f = p; break
    if f is None:
        for alt in ("404.html", "index.html"):  # SPA / pagina de error del sitio
            if (root / alt).is_file() and not Path(rel).suffix: f = root / alt; break
    if f is None: raise HTTPException(404, "not found")
    headers = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
    if f.suffix in (".html", ".htm"):
        html = rewrite(f.read_text(errors="replace"), pid, True)
        b = BANNER % (meta[pid]["expires"], pid)
        html = re.sub(r"</body>", lambda _: b + "</body>", html, count=1, flags=re.I) if re.search(r"</body>", html, re.I) else html + b
        r = HTMLResponse(html, headers=headers)
    elif f.suffix == ".css":
        r = Response(rewrite(f.read_text(errors="replace"), pid, False), media_type=ctype, headers=headers)
    else:
        r = FileResponse(f, media_type=ctype, headers=headers)
    r.set_cookie("pv", pid, max_age=TTL, path="/", samesite="lax", secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https")
    return r

@router.get("/p/{pid}")
def p_root(pid: str):
    return Response(status_code=308, headers={"Location": f"/p/{pid}/"})

@router.get("/p/{pid}/_status")
def status(pid: str):
    ok = ID.fullmatch(pid) and alive(pid)
    return JSONResponse({"active": bool(ok), "expires_at": meta[pid]["expires"] if ok else None,
                         "remaining": max(0, int(meta[pid]["expires"] - time.time())) if ok else 0}, headers={"Cache-Control": "no-store"})

@router.get("/p/{pid}/{path:path}")
def p_file(pid: str, path: str, request: Request):
    return serve(pid, path, request)

@router.post("/api/v1/preview", dependencies=[Depends(m.auth)])
async def make_preview(q: "m.Web", request: Request):
    """Extrae la URL y publica una copia navegable valida 10 minutos."""
    from .v1 import run_clone
    try:
        for u in filter(None, (q.url, q.webhook)): await asyncio.to_thread(m.check_url, u)
    except (ValueError, OSError) as e: raise HTTPException(400, str(e))
    base = base_url(request)
    async def work():
        # La copia servida conserva las respuestas tal cual (la redaccion rompe JSON publico como la config de Firebase);
        # el ZIP del trabajo se redacta igual que siempre.
        files, report = await run_clone(q.url, q.max_pages, redact=False)
        pv = await asyncio.to_thread(create, files, q.url)
        files = {n: m.redact(d) for n, d in files.items()}
        pv["url"] = base + pv["path"]; pv["provider"] = "railway"
        report["preview"] = pv
        return files, report
    return m.start(q.url.split("?")[0], work, q.webhook, 900)

@router.get("/api/v1/previews", dependencies=[Depends(m.auth)])
def list_previews(request: Request):
    return [{"id": k, "url": base_url(request) + f"/p/{k}/", "source": v["source"],
             "remaining": max(0, int(v["expires"] - time.time()))} for k, v in meta.items() if alive(k)]

@router.delete("/api/v1/previews/{pid}", dependencies=[Depends(m.auth)])
def delete_preview(pid: str):
    if not ID.fullmatch(pid) or not (ROOT / pid).is_dir(): raise HTTPException(404, "no such preview")
    shutil.rmtree(ROOT / pid, ignore_errors=True); meta.pop(pid, None)
    return {"deleted": pid}

@router.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
def absolute_fallback(path: str, request: Request):
    """Rutas absolutas del sitio clonado (/assets/x.js): se resuelven con la cookie o el Referer de la preview."""
    pid = request.cookies.get("pv")
    ref = re.search(r"/p/([A-Za-z0-9_-]{16,40})/", request.headers.get("referer", ""))
    if ref: pid = ref.group(1)
    if not pid or not ID.fullmatch(pid) or not alive(pid): raise HTTPException(404, "not found")
    return serve(pid, path, request)

@router.api_route("/{path:path}", methods=["POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def no_backend(path: str, request: Request):
    """Formularios/APIs de la copia: la preview es solo frontend, no hay backend que los reciba."""
    pid = request.cookies.get("pv")
    ref = re.search(r"/p/([A-Za-z0-9_-]{16,40})/", request.headers.get("referer", ""))
    if (ref or pid) and alive(ref.group(1) if ref else pid):
        return JSONResponse({"error": "preview_frontend_only",
                             "detail": "Esta preview es una copia del frontend; el backend original no esta incluido."}, 501)
    raise HTTPException(404, "not found")


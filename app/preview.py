"""Previews temporales: sirven una copia del espejo durante 10 minutos, aisladas y con limpieza automatica.

Aislamiento: cada respuesta lleva `Content-Security-Policy: sandbox` SIN allow-same-origin, asi el JS del sitio
copiado corre en un origen opaco y no puede leer el sessionStorage (API key) ni cookies de esta app.
"""
import asyncio, io, json, mimetypes, re, secrets, shutil, tempfile, time, zipfile
from pathlib import Path
from urllib.parse import unquote
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

TTL, MAX_ACTIVE, MAX_BYTES, MAX_FILES = 600, 5, 120_000_000, 6000
ROOT = Path(tempfile.gettempdir()) / "extractor-previews"
previews: dict[str, dict] = {}
public = APIRouter()
admin = APIRouter()

SANDBOX = "sandbox allow-scripts allow-forms allow-popups allow-modals"
ATTR = re.compile(r"""(\b(?:href|src|action|poster|data-src)\s*=\s*)(["'])/(?!/)""", re.I)
CSS_URL = re.compile(r"""(url\(\s*["']?)/(?!/)""", re.I)
TEXT_REWRITE = {".html", ".htm", ".css"}

SHIM = """<script>(function(){var B=%s;function f(u){return typeof u==='string'&&u[0]==='/'&&u[1]!=='/'&&u.indexOf(B)!==0?B.slice(0,-1)+u:u}
var F=window.fetch;if(F)window.fetch=function(i,o){return F.call(this,typeof i==='string'?f(i):i,o)};
var O=XMLHttpRequest.prototype.open;XMLHttpRequest.prototype.open=function(m,u){arguments[1]=f(u);return O.apply(this,arguments)};
['pushState','replaceState'].forEach(function(k){var h=history[k];history[k]=function(s,t,u){return h.call(this,s,t,f(u))}});
var S=%s;function bar(){var d=document.createElement('div');d.style.cssText='position:fixed;z-index:2147483647;right:12px;bottom:12px;padding:8px 14px;border-radius:999px;font:600 12px system-ui;color:#fff;background:rgba(20,22,40,.72);backdrop-filter:blur(12px);border:1px solid rgba(255,255,255,.25);pointer-events:none';document.documentElement.appendChild(d);
function t(){F.call(window,S).then(function(r){return r.json()}).then(function(j){var s=j.remaining;d.textContent=s>0?'Preview expira en '+Math.floor(s/60)+':'+String(s%%60).padStart(2,'0'):'Preview expirada'}).catch(function(){d.textContent='Preview expirada'})}t();setInterval(t,1000)}
if(document.body)bar();else document.addEventListener('DOMContentLoaded',bar)})()</script>"""


def _clean(name: str) -> str | None:
    parts = [p for p in name.split("/") if p not in ("", ".")]
    return None if ".." in parts or "\\" in name or not parts else "/".join(parts)


def mirror_prefix(names) -> str | None:
    """Carpeta `site/` del espejo (clone: `site/`, extract-all: `clon/site/`)."""
    hits = [n for n in names if n == "site/index.html" or n.endswith("/site/index.html")]
    return min(hits, key=len)[: -len("index.html")] if hits else None


def purge(token: str):
    p = previews.pop(token, None)
    shutil.rmtree(ROOT / token, ignore_errors=True)
    return p


def sweep():
    now = time.time()
    for t in [t for t, p in previews.items() if p["expires"] <= now]: purge(t)
    if ROOT.exists():
        for d in ROOT.iterdir():
            if d.name not in previews: shutil.rmtree(d, ignore_errors=True)


async def janitor():
    shutil.rmtree(ROOT, ignore_errors=True); ROOT.mkdir(parents=True, exist_ok=True)
    while True:
        await asyncio.sleep(5)
        try: sweep()
        except Exception as e: print("preview sweep failed", type(e).__name__)


def create(job: str, files: dict[str, bytes]) -> dict:
    sweep()
    if len(previews) >= MAX_ACTIVE: raise HTTPException(429, f"maximo {MAX_ACTIVE} previews activas; espera a que expire alguna")
    prefix = mirror_prefix(files)
    if prefix is None:
        raise HTTPException(400, "este trabajo no incluye un espejo navegable; usa el modo TODO o Solo clon")
    token, total, n = secrets.token_urlsafe(24), 0, 0
    base = (ROOT / token).resolve(); base.mkdir(parents=True)
    try:
        for name, data in files.items():
            if not name.startswith(prefix): continue
            rel = _clean(name[len(prefix):])
            if rel is None: continue
            total += len(data); n += 1
            if total > MAX_BYTES or n > MAX_FILES: raise HTTPException(413, "el espejo supera el limite de una preview")
            dest = (base / rel).resolve()
            if not dest.is_relative_to(base): continue
            dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(data)
    except BaseException:
        shutil.rmtree(base, ignore_errors=True); raise
    previews[token] = {"job": job, "created": time.time(), "expires": time.time() + TTL, "files": n, "bytes": total, "hits": 0, "forms": 0}
    return info(token)


def info(token: str) -> dict:
    p = previews[token]
    return {"token": token, "url": f"/p/{token}/", "job": p["job"], "files": p["files"], "bytes": p["bytes"],
            "requests": p["hits"], "form_submissions": p["forms"], "remaining": max(0, int(p["expires"] - time.time())), "ttl": TTL}


def live(token: str) -> dict:
    p = previews.get(token)
    if not p or p["expires"] <= time.time():
        purge(token); raise HTTPException(404, "preview expirada o inexistente")
    return p


def resolve(base: Path, path: str) -> Path | None:
    rel = _clean(unquote(path)) or ""
    cands = [base / rel] if rel else []
    if not Path(rel).suffix:
        cands += [base / rel / "index.html", base / (rel + ".html")]
    for c in cands:
        c = c.resolve()
        if c.is_relative_to(base) and c.is_file(): return c
    if Path(rel).suffix: return None
    spa = base / "index.html"  # fallback de SPA para rutas sin extension
    return spa if spa.is_file() else None


def headers(extra=None):
    return {"Content-Security-Policy": SANDBOX, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Access-Control-Allow-Origin": "*", "Cross-Origin-Resource-Policy": "cross-origin", "Cache-Control": "no-store", **(extra or {})}


@public.get("/p/{token}/__status")
def status(token: str):
    live(token); return Response(json.dumps(info(token)), media_type="application/json", headers=headers())


@public.api_route("/p/{token}/{path:path}", methods=["GET", "POST", "HEAD"])
async def serve(token: str, request: Request, path: str = ""):
    p = live(token); p["hits"] += 1
    if request.method == "POST":
        p["forms"] += 1
        return HTMLResponse("<meta charset=utf-8><body style='font:16px system-ui;padding:32px'><h2>Formulario recibido por la preview</h2>"
            "<p>La preview es estatica: no hay servidor que procese este envio y no se guardan los datos. "
            "Reconstruye esta funcion con tu propia API (ver pestana Backend del informe).</p>", headers=headers())
    f = resolve((ROOT / token).resolve(), path)
    if f is None: raise HTTPException(404, "no existe en esta preview")
    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
    data = f.read_bytes()
    if f.suffix.lower() in TEXT_REWRITE:
        text = data.decode("utf-8", "replace"); pre = f"/p/{token}"
        text = CSS_URL.sub(lambda m: f"{m.group(1)}{pre}/", text)
        if f.suffix.lower() != ".css":
            text = ATTR.sub(lambda m: f"{m.group(1)}{m.group(2)}{pre}/", text)
            shim = SHIM % (json.dumps(pre + "/"), json.dumps(f"{pre}/__status"))
            text = re.sub(r"(?i)<head[^>]*>", lambda m: m.group(0) + shim, text, 1) if re.search(r"(?i)<head[^>]*>", text) else shim + text
        data, ctype = text.encode(), ("text/html; charset=utf-8" if f.suffix.lower() != ".css" else "text/css; charset=utf-8")
    return Response(data, media_type=ctype, headers=headers())


@admin.get("/previews")
def list_previews():
    sweep(); return [info(t) for t in previews]


@admin.delete("/previews/{token}")
def delete_preview(token: str):
    if not purge(token): raise HTTPException(404, "no existe")
    return {"deleted": True}

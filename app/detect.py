"""Deteccion de login/CAPTCHA, recursos faltantes, rutas rotas, errores JS, dependencias y huecos de backend.

Solo lee lo que el navegador ya recibio. No copia credenciales ni evita protecciones: cada deteccion apunta a la
integracion oficial que el propietario del sitio debe configurar con SUS propias claves.
"""
import posixpath, re
from collections import Counter
from urllib.parse import urljoin, urlsplit

AUTH = {
  "Google OAuth / Sign in with Google": (r"accounts\.google\.com/(?:gsi/client|o/oauth2)|g_id_onload|apis\.google\.com/js/platform\.js|data-client_id",
      "https://developers.google.com/identity/gsi/web/guides/overview"),
  "Facebook Login": (r"connect\.facebook\.net|facebook\.com/v[\d.]+/dialog/oauth", "https://developers.facebook.com/docs/facebook-login/web"),
  "GitHub OAuth": (r"github\.com/login/oauth", "https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps"),
  "Apple Sign In": (r"appleid\.auth\.js|appleid\.apple\.com/auth", "https://developer.apple.com/documentation/sign_in_with_apple/sign_in_with_apple_js"),
  "Microsoft / Entra ID": (r"login\.microsoftonline\.com|login\.live\.com", "https://learn.microsoft.com/entra/identity-platform/"),
  "Auth0": (r"\.auth0\.com|auth0-spa-js", "https://auth0.com/docs/quickstart/spa"),
  "Firebase Auth": (r"identitytoolkit\.googleapis\.com|firebaseapp\.com/__/auth|firebase/auth", "https://firebase.google.com/docs/auth/web/start"),
  "Clerk": (r"clerk\.(?:accounts\.dev|com)|@clerk/", "https://clerk.com/docs"),
  "Supabase Auth": (r"supabase\.co/auth/v1|@supabase/", "https://supabase.com/docs/guides/auth"),
}
CAPTCHA = {
  "reCAPTCHA": (r"google\.com/recaptcha|g-recaptcha|grecaptcha", "https://developers.google.com/recaptcha/docs/verify"),
  "hCaptcha": (r"hcaptcha\.com|h-captcha", "https://docs.hcaptcha.com/#verify-the-user-response-server-side"),
  "Cloudflare Turnstile": (r"challenges\.cloudflare\.com/turnstile|cf-turnstile", "https://developers.cloudflare.com/turnstile/get-started/server-side-validation/"),
  "Arkose / FunCaptcha": (r"arkoselabs\.com|funcaptcha", "https://developer.arkoselabs.com/docs/verify-api-v4"),
}
SITEKEY = re.compile(r"""data-sitekey=["']([\w-]{20,})["']""")
PASSWORD = re.compile(r"""<input[^>]+type=["']?password""", re.I)
LOCAL_REF = re.compile(r"""(?:src|href)=["']([^"'#?]+)""", re.I)
CDN_LIB = re.compile(r"(?:cdn\.jsdelivr\.net/npm|unpkg\.com|cdnjs\.cloudflare\.com/ajax/libs)/(@?[\w.-]+(?:/[\w.-]+)?)@?([\d][\w.-]*)?", re.I)
ASSET_EXT = re.compile(r"\.(js|mjs|css|png|jpe?g|gif|svg|webp|avif|ico|woff2?|ttf|otf|mp4|webm|json)$", re.I)
TEXT_EXT = (".html", ".htm", ".js", ".mjs", ".css")


def web_pages(report: dict) -> list[dict]:
    """Paginas del extractor web, venga de /extract o de /extract-all."""
    r = report.get("extractors", {}).get("web", {}).get("report") or report
    return r.get("pages", []) if isinstance(r, dict) else []


def _texts(files):
    for n, d in files.items():
        if n.lower().endswith(TEXT_EXT) and len(d) < 2_500_000: yield n, d.decode("utf-8", "ignore")


def detect_integrations(files: dict) -> dict:
    corpus = [(n, t) for n, t in _texts(files)]
    def scan(table):
        out = []
        for name, (rx, doc) in table.items():
            found = sorted({n for n, t in corpus if re.search(rx, t, re.I)})
            if found: out.append({"provider": name, "files": found[:8], "official_docs": doc})
        return out
    keys = sorted({k for _, t in corpus for k in SITEKEY.findall(t)})
    clients = sorted({m for _, t in corpus for m in re.findall(r"[\w-]{20,}\.apps\.googleusercontent\.com", t)})
    forms = sorted({n for n, t in corpus if n.lower().endswith((".html", ".htm")) and PASSWORD.search(t)})
    return {"auth_providers": scan(AUTH), "captcha": scan(CAPTCHA), "password_forms": forms[:20],
            "public_identifiers": {"captcha_site_keys": keys[:10], "google_client_ids": clients[:10]},
            "integration": "Los identificadores publicos se pueden reutilizar solo si eres su propietario. Configura TUS propias claves "
                           "y verifica en servidor con /api/v1/integrations/*. No se copian secretos ni se evita ningun CAPTCHA.",
            "note": "Las claves secretas nunca viajan al navegador, asi que no se pueden ni se intentan extraer."}


def _mirror_pages(files):
    return {n: t for n, t in _texts(files) if n.lower().endswith((".html", ".htm")) and "/site/" in "/" + n}


def broken_refs(files: dict) -> tuple[list, list]:
    """Referencias locales del espejo (recursos y paginas) que no existen como archivo."""
    names, missing, broken = set(files), [], []
    for n, t in _mirror_pages(files).items():
        base, root = posixpath.dirname(n), n.split("site/", 1)[0] + "site"
        for ref in set(LOCAL_REF.findall(t)):
            if re.match(r"(?i)(?:[a-z][a-z0-9+.-]*:|//|data:|mailto:|javascript:)", ref) or ref.strip() == "": continue
            tgt = posixpath.normpath(root + ref if ref.startswith("/") else posixpath.join(base, ref))
            ok = tgt in names or tgt + "/index.html" in names or tgt + ".html" in names
            if ok: continue
            (missing if ASSET_EXT.search(ref) else broken).append({"page": n, "ref": ref})
    return missing[:200], broken[:200]


def dependencies(files: dict, pages: list) -> dict:
    hosts, libs = Counter(), {}
    for p in pages:
        for r in p.get("network", []):
            h = urlsplit(r["url"]).hostname
            if h: hosts[h] += 1
    for n, t in _texts(files):
        for name, ver in CDN_LIB.findall(t): libs[name] = ver or "sin version"
    start = urlsplit(pages[0]["url"]).hostname if pages else None
    tech = sorted({x for p in pages for x in p.get("page", {}).get("tech", [])})
    return {"hosts": [{"host": h, "requests": c, "third_party": h != start} for h, c in hosts.most_common(30)],
            "cdn_libraries": libs, "frameworks": tech}


def backend_gaps(pages: list, integ: dict) -> dict:
    start = urlsplit(pages[0]["url"]).hostname if pages else None
    eps = {}
    for p in pages:
        for r in p.get("network", []):
            if r.get("type") in ("fetch", "xhr"):
                s = urlsplit(r["url"]); k = (r["method"], s.hostname, s.path)
                e = eps.setdefault(k, {"method": r["method"], "host": s.hostname, "path": s.path, "status": r["status"], "own_site": s.hostname == start})
    forms = [{"page": p["url"], "action": f["action"], "method": (f["method"] or "get").upper(), "fields": f["fields"]}
             for p in pages for f in p.get("page", {}).get("forms", [])]
    gaps = [f"{e['method']} {e['host']}{e['path']}: codigo de servidor no accesible desde la web" for e in eps.values() if e["own_site"]]
    gaps += [f"Formulario {f['method']} {f['action']}: el procesamiento ocurre en el servidor y no es visible" for f in forms if f["method"] == "POST"]
    gaps += [f"{a['provider']}: el intercambio de tokens y las claves secretas viven en el servidor" for a in integ["auth_providers"]]
    own = [e for e in eps.values() if e["own_site"]]
    lines = ["# Esqueleto para reconstruir con TU propia API. No contiene logica inventada: cada ruta devuelve 501 hasta que la implementes.",
             "from fastapi import FastAPI, HTTPException", "app = FastAPI()", ""]
    for i, e in enumerate(own[:40]):
        lines += [f"@app.{e['method'].lower() if e['method'].lower() in ('get','post','put','patch','delete') else 'get'}({e['path']!r})",
                  f"def endpoint_{i}(): raise HTTPException(501, 'por implementar: observado con estado {e['status']}')", ""]
    return {"observed_api_calls": list(eps.values())[:100], "forms": forms[:50], "inaccessible": gaps[:100],
            "scope": "El codigo privado del servidor, su base de datos y su configuracion no viajan por HTTP: no se pueden extraer ni se inventan. "
                     "Importa el repositorio, un ZIP o archivos de los que seas propietario, o reconstruye con tus APIs.",
            "api_scaffold": "\n".join(lines)}


def diagnose(files: dict, report: dict) -> dict:
    pages = web_pages(report)
    integ = detect_integrations(files)
    missing, broken = broken_refs(files)
    failed = [{"page": p["url"], "status": r["status"], "type": r["type"], "url": r["url"]}
              for p in pages for r in p.get("network", []) if r["status"] >= 400]
    failed += [{"page": p["url"], "status": 0, "type": f.get("type", ""), "url": f["url"], "error": f.get("error", "")}
               for p in pages for f in p.get("failed_requests", [])]
    errors = [{"page": p["url"], "message": m} for p in pages for m in p.get("js_errors", [])]
    broken_pages = [f for f in failed if f["type"] == "document"]
    return {"integrations": integ,
            "missing_resources": {"failed_requests": failed[:200], "unreferenced_in_mirror": missing},
            "broken_routes": {"documents_failing": broken_pages, "links_without_target_in_mirror": broken},
            "js_errors": errors[:200], "dependencies": dependencies(files, pages), "backend": backend_gaps(pages, integ),
            "summary": {"failed_requests": len(failed), "missing_in_mirror": len(missing), "broken_links": len(broken) + len(broken_pages),
                        "js_errors": len(errors), "auth_providers": len(integ["auth_providers"]), "captcha": len(integ["captcha"])}}

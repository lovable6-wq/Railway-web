import asyncio, io, ipaddress, json, re, socket, zipfile
from urllib.parse import urlsplit

MAX_FILE, MAX_TOTAL = 3_000_000, 60_000_000
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:ghp|gho|ghs|github_pat)_\w{20,}|\bAKIA[0-9A-Z]{16}\b|\bsk[-_](?:live_|proj-|ant-)?[\w-]{16,}"
    r"|\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}|(?<=://)[^/\s:@'\"]+:[^/\s@'\"]+(?=@)"
    r"|(?i:(?:password|passwd|secret|api_?key|access_?token)[\"']?\s*[:=]\s*)[\"'][^\"'\n]{6,}[\"']")
BLOCKED = re.compile(r"(^|/)(\.env[^/]*|id_(rsa|ed25519|ecdsa)|[^/]*\.(pem|key|p12|pfx)|\.npmrc|\.git/.*)$")
NOT_A_PAGE = re.compile(
    r"\.(png|jpe?g|gif|svg|webp|avif|ico|pdf|zip|tar|gz|mp4|webm|mp3|wav|woff2?|ttf|otf"
    r"|css|js|mjs|json|xml|txt|rss|csv|docx?|xlsx?)$", re.I)
ENV = re.compile(r"(?:process\.env\.|os\.environ(?:\.get\()?\[?[\"']|getenv\([\"'])([A-Z][A-Z0-9_]+)")
ROUTE = re.compile(r"(?:\b(?:app|router)\.|@(?:app|router)\.)(get|post|put|patch|delete|route|websocket)\(\s*[\"']([^\"']+)")
REPO_LINK = re.compile(
    r"https?://(?:www\.)?(github|gitlab)\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?(?=[\"'\s)<>]|$)")
_RESERVED_OWNERS = {"marketplace", "sponsors", "about", "pricing", "features", "security",
    "topics", "collections", "events", "trending", "settings", "notifications", "explore",
    "login", "join", "orgs", "apps", "search", "customer-stories", "readme", "site",
    "help", "contact", "pulls", "issues", "codespaces", "copilot"}

def _is_git_head(b: bytes):
    t = b.strip()
    if t.startswith(b"ref: refs/") or re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", t):
        return True, "exposed .git directory: full source history can usually be reconstructed from it"
    return False, ""

def _is_git_config(b: bytes):
    return (True, "exposed .git/config") if b"[core]" in b else (False, "")

def _is_env_body(b: bytes):
    if b.lstrip()[:1] in (b"<", b"{"): return False, ""
    if re.search(rb"(?m)^[A-Z_][A-Z0-9_]*\s*=", b):
        return True, "looks like exposed environment variables (possible live secrets)"
    return False, ""

def _is_php_backup(b: bytes):
    if b"<?php" in b[:200] and (b"DB_" in b or b"password" in b.lower()):
        return True, "exposed PHP config backup (often carries DB credentials)"
    return False, ""

def _is_archive(b: bytes):
    return (True, "exposed source/database backup archive") if b[:2] in (b"PK", b"\x1f\x8b") else (False, "")

def _is_sql_dump(b: bytes):
    head = b[:200].upper()
    if b"CREATE TABLE" in head or b"INSERT INTO" in head or head.startswith(b"-- "):
        return True, "exposed SQL database dump"
    return False, ""

def _is_ds_store(b: bytes):
    return (True, "exposed .DS_Store: can reveal internal file/directory names") if b[:8] == b"\x00\x00\x00\x01Bud1" else (False, "")

"""Read-only checks for a handful of well-known paths where source, config or secrets
leak by accident (an exposed .git, a stray .env, a forgotten backup). Each only reports
that something is exposed, with a short redacted snippet as evidence — it never walks
.git objects or otherwise reconstructs the underlying source."""

def same_site_links(links: list[str], start_url: str) -> list[str]:
    """Same-host, http(s), de-fragmented, de-duplicated — the breadth-first crawl queue
    only ever grows from links that actually belong to the site being extracted."""
    host, out, seen = urlsplit(start_url).hostname, [], set()
    for l in links:
        s = urlsplit(l)
        clean = l.split("#", 1)[0]
        if s.scheme in ("http", "https") and s.hostname == host and clean not in seen:
            seen.add(clean); out.append(clean)
    return out

def find_repo_links(text: str, limit: int = 5) -> list[dict]:
    """Public GitHub/GitLab repo links mentioned on a page (README/footer/meta links,
    package.json homepage, etc.) — used to offer importing a project's real source
    alongside its frontend, never to reach into a site's private, unlinked backend."""
    seen, out = set(), []
    for host, owner, repo in REPO_LINK.findall(text):
        key = (host, owner.lower(), repo.lower())
        if owner.lower() in _RESERVED_OWNERS or not repo or repo == "." or key in seen:
            continue
        seen.add(key)
        out.append({"host": host, "repo": f"{owner}/{repo}"})
        if len(out) >= limit:
            break
    return out

def redact(data: bytes) -> bytes:
    try: text = data.decode()
    except UnicodeDecodeError: return data
    return SECRET.sub("[REDACTED]", text).encode()

def public_ip(host: str, port: int) -> str:
    if port not in (80, 443): raise ValueError("only ports 80 and 443 are allowed")
    ips = [i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not ips or not all(ipaddress.ip_address(i).is_global for i in ips):
        raise ValueError(f"{host} resolves to a non-public address")
    return ips[0]

def check_url(url: str) -> str:
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username:
        raise ValueError("enter a plain http(s) URL")
    public_ip(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    return url

async def _pipe(r, w):
    try:
        while chunk := await r.read(65536):
            w.write(chunk); await w.drain()
    except OSError: pass
    finally: w.close()

async def proxy(reader, writer):
    """Egress filter: connects to the checked IP, so redirects and DNS rebinding cannot reach private hosts."""
    try:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin1")
        method, target, _ = head.split("\r\n")[0].split(" ")
        u = urlsplit("//" + target if method == "CONNECT" else target)
        port = u.port or (443 if method == "CONNECT" else 80)
        ip = await asyncio.to_thread(public_ip, u.hostname, port)
        r, w = await asyncio.open_connection(ip, port)
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        else:
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            lines = [l for l in head.split("\r\n")[1:] if l and not l.lower().startswith(("proxy-", "connection:"))]
            w.write("\r\n".join([f"{method} {path} HTTP/1.1", *lines, "Connection: close", "", ""]).encode("latin1"))
        await asyncio.gather(_pipe(reader, w), _pipe(r, writer))
    except Exception:
        writer.close()

def pack(files: dict, report: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items(): z.writestr("files/" + name, data)
        z.writestr("report.json", json.dumps(report, indent=2))
    return out.getvalue()

def analyze_source(blob: bytes):
    files, total = {}, 0
    report = {"files": [], "excluded": [], "env_names": set(), "routes": [], "dependencies": {},
              "database": [], "config": []}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for i in z.infolist():
            n = i.filename
            if i.is_dir(): continue
            if n.startswith("/") or ".." in n.split("/") or BLOCKED.search(n) or i.file_size > MAX_FILE:
                report["excluded"].append(n); continue
            total += i.file_size
            if total > MAX_TOTAL: raise ValueError("archive exceeds 60 MB unpacked")
            data = redact(z.read(i)); files[n] = data; report["files"].append(n)
            text = data.decode(errors="ignore"); base = n.rsplit("/", 1)[-1]
            report["env_names"].update(ENV.findall(text))
            report["routes"] += [{"method": m, "path": p, "file": n} for m, p in ROUTE.findall(text)]
            if re.search(r"(^|/)(schema\.prisma|migrations?/.+|[^/]+\.sql|models?\.py|alembic\.ini|knexfile\.\w+|drizzle\.config\.\w+)$", n):
                report["database"].append(n)
            if base in ("Dockerfile", "docker-compose.yml", "railway.json", "railway.toml", "Procfile", "vercel.json", "netlify.toml",
                        ".env.example", "nginx.conf", "next.config.js", "vite.config.ts", "vite.config.js") or ".github/workflows/" in n:
                report["config"].append(n)
            if base == "package.json":
                try: report["dependencies"][n] = json.loads(text).get("dependencies", {})
                except (ValueError, AttributeError): report["dependencies"][n] = "unreadable"
            if base == "requirements.txt":
                report["dependencies"][n] = [l for l in text.splitlines() if l and l[0] != "#"]
    report["env_names"] = sorted(report["env_names"])
    return files, report

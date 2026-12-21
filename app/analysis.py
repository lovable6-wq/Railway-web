import json, posixpath, re
from collections import Counter

LANGS = {"js":"JavaScript","jsx":"JavaScript","mjs":"JavaScript","ts":"TypeScript","tsx":"TypeScript","py":"Python",
  "php":"PHP","java":"Java","go":"Go","rb":"Ruby","cs":"C#","rs":"Rust","html":"HTML","css":"CSS","lua":"Lua","luau":"Luau"}
TECH = {"react":"React","next":"Next.js","vue":"Vue","svelte":"Svelte","express":"Express","fastapi":"FastAPI",
  "flask":"Flask","django":"Django","discord.js":"discord.js","discord.py":"discord.py","playwright":"Playwright",
  "prisma":"Prisma","mongoose":"MongoDB","psycopg":"PostgreSQL","pg":"PostgreSQL","tailwindcss":"Tailwind","socket.io":"WebSockets"}
ROLES = {"api_routes": r"\b(app|router)\.(get|post|put|patch|delete)\(|@(app|router)\.",
  "database": r"CREATE TABLE|mongoose\.Schema|models\.Model|sqlite3|prisma", "auth": r"jwt|oauth|bcrypt|x-api-key|passport",
  "websocket": r"WebSocket|socket\.io", "scheduled": r"cron|setInterval|APScheduler"}

def analyze(files: dict) -> dict:
    langs, deps, roles, deploy, broken, graph = Counter(), set(), {k: [] for k in ROLES}, [], [], {}
    for name, data in files.items():
        base = posixpath.basename(name); ext = base.rsplit(".", 1)[-1].lower()
        if ext in LANGS: langs[LANGS[ext]] += data.count(b"\n") + 1
        if base in ("Dockerfile","railway.json","Procfile","docker-compose.yml") or ".github/workflows/" in name: deploy.append(name)
        text = data.decode(errors="ignore")
        if base == "package.json":
            try:
                j = json.loads(text); deps |= set(j.get("dependencies", {})) | set(j.get("devDependencies", {}))
            except (ValueError, AttributeError, TypeError): pass
        if base == "requirements.txt":
            deps |= {re.split(r"[\[=<>~! ;]", l.strip())[0].lower() for l in text.splitlines() if l.strip() and l[0] not in "#-"}
        if ext not in LANGS or ext in ("html","css"): continue
        for role, rx in ROLES.items():
            if re.search(rx, text, re.I): roles[role].append(name)
        if ext in ("js","jsx","mjs","ts","tsx"):
            for spec in re.findall(r"""(?:from\s+|require\(\s*|import\(\s*)['"](\.{1,2}/[^'"]+)['"]""", text):
                p = posixpath.normpath(posixpath.join(posixpath.dirname(name), spec))
                stem = re.sub(r"\.(js|jsx|mjs)$", "", p)
                hit = next((c for c in [p] + [stem + s for s in (".js",".jsx",".mjs",".ts",".tsx")] +
                            [p + "/index" + s for s in (".js",".ts",".tsx")] if c in files), None)
                if hit: graph.setdefault(name, []).append(hit)
                else: broken.append({"file": name, "import": spec})
    return {"lines_by_language": dict(langs.most_common()), "technologies": sorted({TECH[d] for d in deps if d in TECH}),
            "dependencies": sorted(deps), "roles": roles, "deployment": deploy, "import_graph": graph,
            "broken_js_imports": broken, "note": "Heuristic static analysis; verify findings manually."}

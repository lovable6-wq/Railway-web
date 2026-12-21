# Source Extractor

Local: `pip install -r requirements.txt && playwright install chromium && API_KEY=change-me uvicorn app.main:app`

Railway: deploy this folder, set `API_KEY` (long random value) and optionally `GITHUB_TOKEN` (read-only,
fine-grained) and `GITLAB_TOKEN`.

A website extraction:
- follows same-site links breadth-first (`max_pages`, up to 20) the way a site mirror does, respecting
  `robots.txt` — each visited page's metadata, network log and saved files appear under `pages`;
- scans page 1 for public GitHub/GitLab links (README, footer, meta tags) and imports each one's real
  source via the authorized repo API, reported under `linked_repos` and stored under `_repo/...` in the
  export ZIP;
- probes a dozen well-known paths (`/.git/HEAD`, `/.env`, `/backup.zip`, `/dump.sql`, ...) for source,
  config or secrets exposed by accident, reported under `leak_scan` with a short redacted snippet as
  evidence — it only reports the exposure, it never walks `.git` objects or otherwise reconstructs the
  underlying source.

`GET /api/settings` reports server limits and which tokens are configured (never their values).

This only follows links a project itself publishes and flags accidental misconfigurations; there is no
"pull any site's private server source" mode, on purpose — HTTP never carries that code in the first
place, so no crawler, including this one, can retrieve what a server never sends.
History is lost on redeploy unless a volume is mounted at /data; check that the `pwuser` account can write to it.

API docs: `/docs`. Send `X-API-Key`. Webhooks are signed: `X-Signature` = HMAC-SHA256(body, API_KEY).
Lovable or Node.js: call these endpoints from server code only, never with the key in the browser.

Every holder of API_KEY can read whatever GITHUB_TOKEN can. Secret redaction is pattern-based and can miss things.

Not included yet: GitLab, Bitbucket, SSH, commit/branch comparison, repository writing, project reconstruction,
Docker generation for analyzed projects, separate worker service, the other dashboard pages.

## API v1 y despliegue
Variables: `API_KEY` (obligatoria), `GITHUB_TOKEN`, `GITLAB_TOKEN`, `BITBUCKET_TOKEN` (opcionales), `DB_PATH`.
En Railway: despliega con el Dockerfile, monta un volumen en `/data` y define `API_KEY`. Si el volumen no permite escritura, define `RAILWAY_RUN_UID=0`.
Local: `pip install -r requirements.txt && playwright install chromium && API_KEY=clave uvicorn app.main:app`
Ejemplo: `curl -H "x-api-key: $API_KEY" -H "content-type: application/json" -d '{"url":"https://example.com"}' $BASE/api/v1/extract`
Desde Lovable o un bot, llama a la API solo desde el servidor; nunca pongas la clave en el navegador.
Pruebas: `python test_core.py && python test_v1.py`

## Clonado
`POST /api/v1/clone` usa `perfectclone` (MIT, ver third_party/) y captura solo el frontend.


## Interfaz simplificada y límite de extracción
La interfaz principal ofrece un campo URL y un botón. Cada extracción web acepta hasta 100 páginas del mismo host (`max_pages: 1..100`). La extracción recopila únicamente contenido y recursos que el navegador puede recibir públicamente; no puede recuperar el código privado del servidor. Para analizar el código de un proyecto, importa su repositorio o sube un ZIP de código al endpoint correspondiente.

### API principal
`POST /api/v1/extract` con `{"url":"https://ejemplo.com","max_pages":100}` y cabecera `x-api-key`.
Consulta `GET /api/v1/jobs/{id}` y descarga el ZIP con `GET /api/v1/jobs/{id}/download`.


## Recuperación de source maps publicados

El extractor detecta `sourceMappingURL` en bundles JavaScript/CSS y las cabeceras
`SourceMap`/`X-SourceMap`. Si el mapa contiene `sourcesContent`, reconstruye los
archivos originales (por ejemplo `.js`, `.ts`, `.tsx` y CSS) dentro de
`_recovered_sources/` en el ZIP. También admite mapas inline `data:` e indexed maps.

La recuperación es best-effort: si el mapa no está publicado o no incluye
` sourcesContent`, no se puede reconstruir el contenido original desde ese mapa.
No busca rutas privadas ni intenta acceder al código backend del servidor.

Referencias técnicas: `source-map-cloner` (jonluca), `sourcedump` (Ademking),
`orsinium-labs/sourcemap` y `denandz/sourcemapper`. Esta integración implementa
la lectura de mapas dentro del backend Python para evitar requerir Node o Go en Railway.

## Extraccion completa
`POST /api/v1/extract-all` con `{"url":"https://ejemplo.com","max_pages":20}` ejecuta la extraccion web y el clonado en un solo trabajo y analiza el resultado.

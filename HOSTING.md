# Instalar en cualquier hosting

Requisito: un servidor que ejecute procesos continuos (Docker, o Python 3.10+ con Chromium).

## Docker (VPS, o plataformas que aceptan Dockerfile: Railway, Render, Fly.io...)
1. Copia `.env.example` a `.env` y cambia `API_KEY`.
2. `docker compose up -d --build`
3. En plataformas: despliega el Dockerfile, define `API_KEY` y monta un volumen en `/data`.

## Sin Docker
    pip install -r requirements.txt
    playwright install --with-deps chromium    # en Windows/macOS sin --with-deps
    python run.py

## Interfaz en otro hosting (estático)
Sube `app/index.html`, escribe en ella la URL de la API y define en el servidor
`ALLOWED_ORIGINS=https://tu-web.com`. Si la web usa HTTPS, la API también debe usarlo.

## No sirve para
Hosting compartido solo PHP/HTML ni funciones serverless (Vercel, Netlify): ahí solo puede ir la interfaz.
Se recomiendan al menos 2 GB de RAM (estimación, no medida).

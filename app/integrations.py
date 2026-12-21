"""Verificacion en servidor con las APIs oficiales. Usa TUS claves (variables de entorno); nada se copia de otros sitios."""
import os
import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from . import main as m

router = APIRouter(prefix="/api/v1/integrations", dependencies=[Depends(m.auth)])
CAPTCHA = {"recaptcha": ("RECAPTCHA_SECRET", "https://www.google.com/recaptcha/api/siteverify"),
           "hcaptcha": ("HCAPTCHA_SECRET", "https://api.hcaptcha.com/siteverify"),
           "turnstile": ("TURNSTILE_SECRET", "https://challenges.cloudflare.com/turnstile/v0/siteverify")}


class Captcha(BaseModel):
    provider: str
    token: str
    remoteip: str | None = None


class GoogleToken(BaseModel):
    id_token: str


@router.get("/status")
def status():
    return {"google": {"configured": bool(os.getenv("GOOGLE_CLIENT_ID")), "env": "GOOGLE_CLIENT_ID"},
            "captcha": {k: {"configured": bool(os.getenv(v[0])), "env": v[0]} for k, v in CAPTCHA.items()}}


@router.post("/captcha/verify")
async def captcha(q: Captcha):
    if q.provider not in CAPTCHA: raise HTTPException(400, "provider: recaptcha, hcaptcha o turnstile")
    env, url = CAPTCHA[q.provider]
    if not (secret := os.getenv(env)): raise HTTPException(409, f"falta la variable {env}")
    data = {"secret": secret, "response": q.token, **({"remoteip": q.remoteip} if q.remoteip else {})}
    async with httpx.AsyncClient(timeout=10) as c: r = await c.post(url, data=data)
    j = r.json()
    return {"success": bool(j.get("success")), "error_codes": j.get("error-codes", []), "hostname": j.get("hostname")}


@router.post("/google/verify")
async def google(q: GoogleToken):
    if not (cid := os.getenv("GOOGLE_CLIENT_ID")): raise HTTPException(409, "falta la variable GOOGLE_CLIENT_ID")
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": q.id_token})
    if r.status_code != 200: raise HTTPException(401, "token rechazado por Google")
    j = r.json()
    if j.get("aud") != cid: raise HTTPException(401, "el token no es para tu client ID")
    return {"valid": True, "sub": j.get("sub"), "email": j.get("email"), "email_verified": j.get("email_verified")}

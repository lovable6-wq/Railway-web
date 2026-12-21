"""Python client, usable from a Discord bot. Needs BASE_URL and API_KEY."""
import asyncio, os, httpx

async def extract(url: str) -> bytes:
    async with httpx.AsyncClient(base_url=os.environ["BASE_URL"], headers={"X-API-Key": os.environ["API_KEY"]}, timeout=60) as c:
        job = (await c.post("/api/extract", json={"url": url})).raise_for_status().json()["id"]
        while (s := (await c.get(f"/api/jobs/{job}")).raise_for_status().json())["status"] in ("queued", "running"):
            await asyncio.sleep(2)
        if s["status"] == "error": raise RuntimeError(s["report"]["error"])
        return (await c.get(f"/api/jobs/{job}/zip")).raise_for_status().content

# discord.py, inside your bot:
#   @bot.command()
#   async def grab(ctx, url: str):
#       await ctx.send(file=discord.File(io.BytesIO(await extract(url)), "export.zip"))

import os, tempfile, time, unittest
os.environ.update(API_KEY="k", DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"))
from fastapi.testclient import TestClient
from app import main as m, v1

class Full(unittest.TestCase):
    def test_merges_and_survives_one_failure(self):
        async def web(url, n): return {"a.js": b"fetch('/x')"}, {"pages": []}
        async def ok(url, n): return {"site/index.html": b"<p>"}, {}
        async def bad(url, n): raise RuntimeError("boom")
        old = m.extract, v1.run_clone, m.check_url
        m.extract, m.check_url = web, lambda u: u
        h = {"x-api-key": "k"}
        try:
            with TestClient(m.app) as c:
                for clone, count in ((ok, 2), (bad, 1)):
                    v1.run_clone = clone
                    j = c.post("/api/v1/extract-all", headers=h, json={"url": "https://example.com"}).json()["id"]
                    for _ in range(50):
                        if c.get(f"/api/v1/jobs/{j}", headers=h).json()["status"] == "done": break
                        time.sleep(.1)
                    r = c.get(f"/api/v1/jobs/{j}/results", headers=h).json()
                    self.assertEqual(len(r["files"]), count)
                self.assertEqual(r["report"]["extractors"]["clon"]["status"], "error")
                self.assertEqual(len(c.get("/api/v1/jobs", headers=h).json()), 2)
        finally:
            m.extract, v1.run_clone, m.check_url = old
unittest.main()

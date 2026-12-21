import io, os, tempfile, time, unittest, zipfile
os.environ.update(API_KEY="k", DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"))
from app.analysis import analyze

class Analysis(unittest.TestCase):
    def test_analyze(self):
        r = analyze({"package.json": b'{"dependencies":{"express":"1"}}', "a.js": b"require('./b'); require('./no')", "b.js": b""})
        self.assertEqual(r["technologies"], ["Express"])
        self.assertEqual(r["import_graph"], {"a.js": ["b.js"]})
        self.assertEqual(r["broken_js_imports"][0]["import"], "./no")

class Api(unittest.TestCase):
    def test_flow(self):
        from fastapi.testclient import TestClient
        from app.main import app
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z: z.writestr("app.py", "print(1)\n")
        h = {"x-api-key": "k"}
        with TestClient(app) as c:
            self.assertEqual(c.get("/api/v1/jobs").status_code, 401)
            j = c.post("/api/v1/source/analyze", headers=h, files={"file": ("a.zip", b.getvalue())}).json()["id"]
            for _ in range(50):
                if c.get(f"/api/v1/jobs/{j}", headers=h).json()["status"] == "done": break
                time.sleep(.1)
            self.assertIn("Python", c.get(f"/api/v1/jobs/{j}/results", headers=h).json()["analysis"]["lines_by_language"])
            self.assertIn("print", c.get(f"/api/v1/jobs/{j}/files?path=app.py", headers=h).json()["text"])
unittest.main()

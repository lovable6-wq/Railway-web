import asyncio, io, unittest, zipfile
from app.core import LEAK_PROBES, analyze_source, check_url, find_repo_links, proxy, redact, same_site_links

class T(unittest.TestCase):
    def test_private_blocked(self):
        for u in ("http://127.0.0.1", "http://169.254.169.254/x", "http://[::1]/", "file:///etc/passwd", "http://10.0.0.1:443"):
            with self.assertRaises(ValueError): check_url(u)
    def test_redact(self):
        self.assertNotIn(b"hunter22", redact(b'password = "hunter22"'))
        self.assertNotIn(b"pw123", redact(b"postgres://u:pw123@db/x"))
    def test_zip(self):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr(".env", "A=1"); z.writestr("../x", "1")
            z.writestr("a.js", 'app.get("/users", h); process.env.DB_URL')
        files, r = analyze_source(b.getvalue())
        self.assertEqual(list(files), ["a.js"])
        self.assertEqual(r["routes"][0]["path"], "/users")
        self.assertEqual(r["env_names"], ["DB_URL"])
    def test_repo_links(self):
        html = ('<a href="https://github.com/octocat/hello-world">repo</a> '
                '<a href="https://github.com/octocat/hello-world/issues">issues</a> '
                '<a href="https://github.com/marketplace/actions/foo">not a repo</a> '
                '<a href="https://gitlab.com/group/project.git">gl</a>')
        got = find_repo_links(html)
        self.assertEqual(got, [{"host": "github", "repo": "octocat/hello-world"},
                                {"host": "gitlab", "repo": "group/project"}])
    def test_leak_probes(self):
        checks = dict(LEAK_PROBES)
        self.assertTrue(checks["/.git/HEAD"](b"ref: refs/heads/main\n")[0])
        self.assertTrue(checks["/.git/config"](b"[core]\n\trepositoryformatversion = 0")[0])
        self.assertTrue(checks["/.env"](b"DB_PASSWORD=hunter2\nAPI_KEY=abc\n")[0])
        self.assertFalse(checks["/.env"](b"<html>not found</html>")[0])
        self.assertTrue(checks["/dump.sql"](b"-- MySQL dump\nCREATE TABLE users (id int);")[0])
        self.assertTrue(checks["/backup.zip"](b"PK\x03\x04rest-of-zip")[0])
        self.assertFalse(checks["/backup.zip"](b"<html>404</html>")[0])
    def test_same_site_links(self):
        links = ["https://a.com/x", "https://a.com/x#frag", "https://a.com/y",
                 "https://other.com/z", "mailto:x@a.com", "https://a.com/y"]
        self.assertEqual(same_site_links(links, "https://a.com/"), ["https://a.com/x", "https://a.com/y"])
    def test_proxy_refuses_loopback(self):
        async def go():
            s = await asyncio.start_server(proxy, "127.0.0.1", 0)
            r, w = await asyncio.open_connection(*s.sockets[0].getsockname())
            w.write(b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n")
            self.assertEqual(await r.read(), b""); s.close()
        asyncio.run(go())
unittest.main()

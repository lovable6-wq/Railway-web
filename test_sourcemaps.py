import json
from app.sourcemaps import recover_source_map, decode_data_uri


def test_recover_sources_content():
    blob = json.dumps({"version": 3, "sources": ["../src/App.tsx", "src/a.js"],
                       "sourcesContent": ["export default 1", "console.log(2)"]}).encode()
    files, info = recover_source_map(blob, "example.com", "https://example.com/app.js", 10000, 20000)
    assert info["sources"] == 2
    assert all(name.startswith("_recovered_sources/example.com/") for name in files)
    assert b"export default 1" in files[next(k for k in files if k.endswith("App.tsx"))]


def test_inline_data_uri():
    import base64
    payload = base64.b64encode(b'{"version":3}').decode()
    assert decode_data_uri("data:application/json;base64," + payload) == b'{"version":3}'

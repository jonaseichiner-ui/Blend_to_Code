"""Command line, web server and zstd decoder. Needs only pytest."""

import http.client
import json
import os
import pathlib
import re
import socket
import struct
import subprocess
import sys
import threading
import zlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import main as b2c  # noqa: E402


# --------------------------------------------------------------------- CLI
def cli(*args, **env):
    return subprocess.run(
        [sys.executable, str(ROOT / "main.py"), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
        env={**os.environ, **env})


@pytest.mark.parametrize("args", [
    ["scene.blend", "--unknown"], ["scene.blend", "--target-verts", "many"],
    ["scene.blend", "--jobs", "-1"], ["99999999"], ["--info"],
    ["a.blend", "b.blend"]])
def test_wrong_arguments(args):
    result = cli(*args)
    assert result.returncode == 2
    assert "usage:" in result.stderr


@pytest.mark.parametrize("option", [[], ["--info"]])
def test_unreadable_files(option, tmp_path):
    bad = tmp_path / "bad.blend1"
    bad.write_bytes(b"BLENDER-v405" + b"x" * 50)
    for path in (bad, tmp_path / "missing.blend"):
        result = cli(path, *option)
        assert result.returncode == 1
        assert result.stderr.startswith("ERROR: ")
        assert "Traceback" not in result.stderr


@pytest.mark.parametrize("size", [-20, 2 ** 30])
def test_wrong_block_size_ends(size):
    """A negative size led back to the same block, without an end."""
    data = b"BLENDER-v405" + struct.pack("<4siQii", b"DATA", size, 1, 0, 1)
    with pytest.raises(b2c.BlendExportError, match="damaged"):
        b2c.export_blend_to_code(data + bytes(64))


@pytest.mark.parametrize("data, hint", [
    (b"Kaydara FBX Binary", "FBX"), (b"PK\x03\x04", "ZIP"), (b"hello", "not a")])
def test_other_files_are_named(data, hint):
    with pytest.raises(b2c.BlendExportError, match=hint):
        b2c.analyze_blend(data + bytes(64))


def test_output_must_not_replace_the_input(tmp_path):
    path = tmp_path / "scene.blend"
    path.write_bytes(b"data")
    assert cli(path, "-o", path).returncode == 1
    assert path.read_bytes() == b"data"


def test_benchmark_must_not_replace_a_blend_file(tmp_path):
    path = tmp_path / "scene.blend"
    path.write_bytes(b"data")
    assert cli("--benchmark", path).returncode == 2
    assert path.read_bytes() == b"data"


def test_busy_port_and_port_argument():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "main.py"), str(port), "--no-browser"],
            stdout=subprocess.PIPE, text=True, env={**os.environ, "PORT": "9"})
        try:
            url = process.stdout.readline().split()[-1]
        finally:
            process.kill()
            process.wait()
            process.stdout.close()
    assert url.startswith("http://127.0.0.1:")
    assert port < int(url.rstrip("/").rsplit(":", 1)[1]) <= port + 20


def test_second_start_opens_the_running_page(monkeypatch, capsys):
    server = b2c._ThreadingHTTPServer(("127.0.0.1", 0), b2c._SingleHandler)
    server.local_only = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opened = []
    monkeypatch.setattr(b2c._webbrowser, "open", opened.append)
    try:
        assert b2c._single_serve(port=server.server_port) == 0
    finally:
        server.shutdown()
        server.server_close()
    assert opened == [f"http://127.0.0.1:{server.server_port}/"]
    assert "already running" in capsys.readouterr().out
    assert not b2c._is_running("127.0.0.1", server.server_port)


@pytest.mark.skipif(os.name != "nt", reason="only for Windows")
def test_start_bat(tmp_path):
    def start(*args):
        return subprocess.run(
            ["cmd", "/c", str(ROOT / "start.bat"), *map(str, args)],
            capture_output=True, text=True, timeout=120, cwd=tmp_path,
            stdin=subprocess.DEVNULL)
    result = start("--version")
    assert result.returncode == 0 and b2c.__version__ in result.stdout
    scene = tmp_path / "my scene.blend"
    scene.write_bytes((ROOT / "tests/files/old_file.blend").read_bytes())
    result = start(scene)
    assert result.returncode == 0, result.stdout + result.stderr
    code = (tmp_path / "my scene_code.py").read_text(encoding="utf-8")
    compile(code, "code", "exec")
    scene.write_bytes(b"damaged")
    result = start(scene)
    assert result.returncode == 1 and "went wrong" in result.stdout


def test_help_and_version():
    assert b2c.__version__ in cli("--version").stdout
    text = cli("--help").stdout
    for option in ("--info", "--host", "--no-uvs", "--readable"):
        assert option in text


# ---------------------------------------------------------- compressed text
def unpack(text):
    space = {}
    exec(b2c.SCRIPT_HELPERS["_unpack"], space)
    return space["_unpack"](text)


def png(rows, width, extra=b""):
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    data = zlib.compress(rows, 1)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(
        ">IIBBBBB", width, len(rows) // (width * 3 + 1), 8, 2, 0, 0, 0))
        + extra + chunk(b"IDAT", data[:500]) + chunk(b"IDAT", data[500:])
        + chunk(b"tEXt", b"after") + chunk(b"IEND", b""))


@pytest.mark.parametrize("have_lzma", [True, False])
def test_packed_text(monkeypatch, have_lzma):
    if not have_lzma:
        monkeypatch.setattr(b2c, "lzma", None)
    for data in (b"", b"a", bytes(range(256)) * 9, "\u00e4\ud83d\ude00".encode(
            "utf-8", "surrogatepass")):
        for text in (b2c._packed_text(data), b2c._packed_text(data, True),
                     b2c._packed_file(data)):
            assert unpack(text) == data
            assert not set(text) & set("'\"\\\n")


F32 = struct.Struct("<f")


@pytest.mark.parametrize("have_lzma", [True, False])
@pytest.mark.parametrize("rows", [
    [()], [(), (1,), (2, 3, 4), ()], [(1.5,)], [tuple(range(500))],
    [(0, 1, 2, 3)], [(i, i + 1, i + 8, i + 7) for i in range(900)],
    [(i // 7, i, F32.unpack(F32.pack(i / 9))[0]) for i in range(900)],
    [(F32.unpack(F32.pack(i % 5 / 9))[0], float(i % 3)) for i in range(900)],
    [(-2 ** 31, 2 ** 31 - 1), (2 ** 30, -2 ** 30), (0, -1)],
    [(float("inf"), -1e38), (1e-45, float("-inf")), (0.0, 3e38)],
    [(-3.0, 2.0 ** 100), (16777216.0, -2.0 ** 31)],
    [(True, 1.0), (False, 0.5)]])
def test_packed_rows(monkeypatch, rows, have_lzma):
    if not have_lzma:
        monkeypatch.setattr(b2c, "lzma", None)
    text = b2c._packed_rows(rows)
    assert not set(text) & set("'\"\\\n")
    back = b2c._script_helpers()[1](text)
    assert b2c._same_numbers(rows, back)
    if not any(1e38 < abs(v) < float("inf") or 0 < abs(v) < 1e-40
               for row in rows for v in row):
        assert back == rows
    # whole numbers stay whole: they are used as indices
    for column, found in zip(zip(*rows), zip(*back)):
        if float not in map(type, column):
            assert set(map(type, found)) == {int}


def test_packed_rows_with_too_large_numbers():
    with pytest.raises(OverflowError):
        b2c._packed_rows([(2 ** 40, 1), (3, 4)])


@pytest.mark.parametrize("wrong", [
    [(1, 0.5)], [(1, 0.5), (2, 0.25, 0)], [(1, 0.5), (3, 0.25)],
    [(1, 0.5), (2, 0.25000003)]])
def test_different_numbers_are_noticed(wrong):
    rows = [(1, 0.5), (2, 0.25)]
    assert b2c._same_numbers(rows, list(rows))
    assert not b2c._same_numbers(rows, wrong)


@pytest.mark.parametrize("value, text", [
    (0.5, "0.5"), (30.0, "30"), (0.0, "0"), (1e6, "1e+06"), (-2.25, "-2.25"),
    (0.10000000149011612, "0.1"), (0.3333333432674408, "0.33333334"),
    (16777216.0, "16777216"), (0.1, "0.1"), (float("nan"), "0.0")])
def test_shortest_number(value, text):
    assert b2c.fnum(value) == text


@pytest.mark.parametrize("high", [80, 4000])
def test_packed_png(high):
    rows = b"".join(b"\0" + bytes((x * y) % 251 for x in range(300))
                    for y in range(80)) * (high // 80)
    data = png(rows, 100)
    text = b2c._packed_file(data)
    assert text[0] in ("34" if high == 80 else "4") and len(text) < len(data)
    found = unpack(text)

    def read(data):
        chunks, pos = [], 8
        while pos < len(data):
            size = int.from_bytes(data[pos:pos + 4], "big")
            kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + size]
            assert zlib.crc32(kind + body) == int.from_bytes(
                data[pos + 8 + size:pos + 12 + size], "big")
            chunks.append((kind, body))
            pos += size + 12
        return [c for c in chunks if c[0] != b"IDAT"], zlib.decompress(
            b"".join(b for k, b in chunks if k == b"IDAT"))
    assert read(found) == read(data)
    # damaged pictures stay as they are
    for broken in (data[:-3], data[:60], data[:80] + b"x" + data[81:]):
        assert unpack(b2c._packed_file(broken)) == broken


# -------------------------------------------------------------------- zstd
@pytest.mark.parametrize("data", [
    "28b52ffd0000", "28b52ffd", "28b52ffd2005", "28b52ffd200529000068656c",
    "502a4d18ff000000"])
def test_incomplete_zstd_data(data):
    with pytest.raises(b2c._PzError):
        b2c._pzstd_decompress(bytes.fromhex(data))


def test_small_zstd_frames():
    raw = bytes.fromhex("28b52ffd2005290000") + b"hello"
    repeated = bytes.fromhex("28b52ffd2005" + "2b0000") + b"a"
    assert b2c._pzstd_decompress(raw + repeated) == b"helloaaaaa"


# ------------------------------------------------------------------ server
@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(b2c, "_SINGLE_MAX_UPLOAD", 3 * 1024 * 1024)
    monkeypatch.setattr(b2c._SingleHandler, "log_message", lambda *a: None)
    srv = b2c._ThreadingHTTPServer(("127.0.0.1", 0), b2c._SingleHandler)
    srv.local_only = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def request(server, method, path, body=None, headers=None):
    con = http.client.HTTPConnection("127.0.0.1", server.server_port,
                                     timeout=20)
    try:
        con.request(method, path, body, headers or {})
        answer = con.getresponse()
        return answer.status, answer.read()
    finally:
        con.close()


def test_pages(server):
    assert request(server, "GET", "/")[0] == 200
    assert request(server, "HEAD", "/")[0] == 200
    page = request(server, "GET", "/")[1].decode()
    assert 'id="tutorialBtn"' in page and "Pack Resources" in page
    assert request(server, "GET", "/api/health")[0] == 200
    assert request(server, "GET", "/nothing")[0] == 404
    # every screenshot that the tutorial names is there, and none is unused
    photos = [name for step in re.findall(r"photos: \[(\[.*?\])\]", page)
              for name in re.findall(r"\['(\w+)'", step)]
    assert sorted(photos) == sorted(b2c.TUTORIAL_PHOTOS)
    for name in photos:
        status, data = request(server, "GET", f"/tutorial/{name}.webp")
        assert status == 200
        assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    assert request(server, "GET", "/tutorial/other.webp")[0] == 404


@pytest.mark.parametrize("path", ["/api/check", "/api/analyze",
                                  "/api/convert", "/api/parse"])
def test_upload_limit(server, path):
    status, body = request(server, "POST", path, b"#" * (6 * 1024 * 1024))
    assert status == 413 and b"too large" in body
    assert request(server, "POST", path)[0] == 400


def test_unknown_endpoint_with_upload(server):
    assert request(server, "POST", "/x", b"#" * (6 * 1024 * 1024))[0] == 404


def test_incomplete_upload(server):
    with socket.create_connection(("127.0.0.1", server.server_port)) as con:
        con.sendall(b"POST /api/analyze HTTP/1.1\r\nHost: localhost\r\n"
                    b"Content-Length: 1000\r\n\r\nBLENDER")
        con.shutdown(socket.SHUT_WR)
        answer = b""
        while part := con.recv(65536):
            answer += part
    assert b" 400 " in answer and b"incomplete" in answer


def test_other_sites_are_refused(server):
    own = f"127.0.0.1:{server.server_port}"
    for headers, status in (
            ({"Host": "evil.example"}, 403),
            ({"Origin": "https://evil.example"}, 403),
            ({"Origin": f"http://{own}"}, 200)):
        assert request(server, "POST", "/api/check", b"a = 1",
                       headers)[0] == status


def test_job_ids_cannot_be_guessed(server):
    ids = {json.loads(request(server, "POST", "/api/convert", b"x")[1])["job"]
           for _ in range(12)}
    assert len(ids) == 12 and all(len(i) >= 20 for i in ids)
    assert request(server, "GET", "/api/convert/status?id=job1")[0] == 404


def test_syntax_check(server):
    for code, ok in (("a = 1", True), ("a = (", False)):
        _status, body = request(server, "POST", "/api/check", code.encode())
        assert json.loads(body)["ok"] is ok


# ------------------------------------------------------ Sliders of the viewer
@pytest.mark.parametrize("text, value", [
    ("var * 2 + 1", 7), ("max(0, min(1, var))", 1), ("sin(pi / 2)", 1),
    ("1 if var > 2 and not var == 5 else 0", 1), ("math.sqrt(var + 1)", 2),
    ("clamp(var, 0, 2)", 2), ("-var ** 2", -9)])
def test_driver_expressions(text, value):
    assert b2c._Formula.value(text, {"var": 3.0}) == pytest.approx(value)


@pytest.mark.parametrize("text", [
    "__import__('os').getcwd()", "bpy.data", "var.__class__", "open('x')",
    "[x for x in (1, 2)]", "9 ** 9 ** 9 ** 9", "unknown", "lambda: 1", "("])
def test_driver_expressions_run_no_code(text):
    with pytest.raises((ValueError, KeyError, TypeError, AttributeError,
                        SyntaxError, ArithmeticError)):
        b2c._Formula.value(text, {"var": 3.0})


def test_preview_of_the_server(server):
    path = ROOT / "tests" / "files" / "rig.blend"
    status, text = request(server, "POST", "/api/analyze", path.read_bytes())
    scene = json.loads(text)["scene_preview"]
    assert status == 200 and scene["id"]

    def state(**wish):
        return request(server, "POST", "/api/preview/state",
                       json.dumps(wish).encode())
    status, text = state(id=scene["id"], frame=None, changes={})
    assert status == 200 and set(json.loads(text)) == {
        "items", "places", "bones", "keys"}
    assert [c["n"] for c in scene["controls"]] == ["Mouth"]
    wish = {scene["controls"][0]["id"][0]: 0.5}
    status, text = state(id=scene["id"], frame=None, changes=wish)
    assert status == 200 and json.loads(text)["keys"] == {"0": [0.5]}
    status, text = request(
        server, "GET", f"/api/preview/morph?id={scene['id']}&g=0&k=Open")
    assert status == 200 and set(json.loads(text)) == {"i", "d"}
    # moving something, and the script with it
    grip = {"grip": ["Cube", None], "pull": {"by": [1, 0, 0]}}
    status, text = state(id=scene["id"], changes={}, **grip)
    found = json.loads(text)
    assert status == 200 and found["grip"]["at"][0] == pytest.approx(1)
    assert state(id=scene["id"], changes={}, grip=["?", None])[0] in (200, 400)
    status, text = request(server, "POST", "/api/edits",
                           json.dumps(found["set"]).encode())
    edits = json.loads(text)["id"]
    codes = [json.loads(request(
        server, "POST", "/api/parse" + query, path.read_bytes())[1])["code"]
        for query in ("", "?edits=" + edits, "?edits=unknown")]
    assert codes[0] == codes[2] != codes[1]
    assert request(server, "POST", "/api/edits", b"[1")[0] == 400
    unknown = json.dumps(["OBJECT", "?", "location", 0])
    assert state(id=scene["id"], changes={unknown: 1})[0] == 200
    assert state(id=scene["id"], changes={"x": 1})[0] == 400
    assert state(id="?", changes={})[0] == 404
    for url in ("image?id=?&n=0", f"image?id={scene['id']}&n=999",
                f"image?id={scene['id']}&n=-1", "morph?id=?&g=0&k=a",
                f"morph?id={scene['id']}&g=999&k=a"):
        assert request(server, "GET", "/api/preview/" + url)[0] == 404


def test_added_texture(server):
    status, text = request(server, "POST", "/api/texture", b"content",
                           {"X-Filename": "Skin%201.PNG"})
    key = json.loads(text)["id"]
    assert status == 200
    assert b2c._textures([key, "unknown"]) == {"skin 1.png": b"content"}

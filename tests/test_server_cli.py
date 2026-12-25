"""Command line, web server and zstd decoder. Needs only pytest."""

import base64
import hashlib
import http.client
import json
import math
import os
import pathlib
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import types
import urllib.parse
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


def test_the_port_as_an_argument():
    """--port does what the bare port number does, and only one of them."""
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "main.py"), "--port", str(port),
             "--no-browser"], stdout=subprocess.PIPE, text=True,
            env={**os.environ, "PORT": "9"})
        try:
            url = process.stdout.readline().split()[-1]
        finally:
            process.kill()
            process.wait()
            process.stdout.close()
    assert url.startswith("http://127.0.0.1:")
    assert port < int(url.rstrip("/").rsplit(":", 1)[1]) <= port + 20
    both = cli("8000", "--port", "8001")
    assert both.returncode == 2 and "not both" in both.stderr


def test_everything_can_be_left_out():
    """The page has switches for these: the command line has them too."""
    blend = ROOT / "tests" / "files" / "rig.blend"
    full = cli(blend)
    assert full.returncode == 0
    small = cli(blend, "--no-animation", "--no-nodes", "--no-texts")
    assert small.returncode == 0
    assert 0 < len(small.stdout) <= len(full.stdout)
    compile(small.stdout, "rig.py", "exec")


def test_second_start_opens_the_running_page(monkeypatch, capsys):
    server = b2c._ThreadingHTTPServer(("127.0.0.1", 0), b2c._SingleHandler)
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
    assert not b2c._is_running(server.server_port)


@pytest.mark.parametrize("how", ["python", pytest.param(
    "double-click", marks=pytest.mark.skipif(
        os.name != "nt" or not shutil.which("py"),
        reason="only for Windows"))])
def test_opening_the_file_starts_everything(how, tmp_path, monkeypatch):
    """main.py without arguments, from any folder: server and browser."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    browser, opened = tmp_path / "browser.py", tmp_path / "opened.txt"
    browser.write_text(
        "import sys\nopen(sys.argv[1], 'w').write(sys.argv[2])")
    command = [pathlib.Path(p).as_posix()
               for p in (sys.executable, browser, opened)]
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.setenv(
        "BROWSER", " ".join(f"'{part}'" for part in command) + " %s")
    monkeypatch.chdir(tmp_path)
    if how == "python":
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "main.py")], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:  # the command that Windows has for Python files, in a new window
        process = subprocess.Popen(
            ["py", str(ROOT / "main.py")],
            creationflags=subprocess.CREATE_NEW_CONSOLE)
    try:
        for _ in range(300):
            if opened.exists() and opened.read_text():
                break
            time.sleep(0.1)
        assert opened.read_text() == f"http://127.0.0.1:{port}/"
        assert b2c._is_running(port)
    finally:
        if how == "double-click":  # `py` starts Python as its child
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                           capture_output=True)
        process.kill()
        process.wait()


@pytest.mark.parametrize("args, system, waits", [
    ([], "nt", True), (["8000"], "nt", False), ([], "posix", False)])
def test_window_stays_open_after_an_error(args, system, waits, monkeypatch):
    def broken(argv):
        raise ValueError("broken")
    asked = []
    monkeypatch.setattr(b2c, "_standalone_main", broken)
    monkeypatch.setattr("traceback.print_exc", lambda: None)
    monkeypatch.setattr("builtins.input", asked.append)
    with monkeypatch.context() as patch:
        patch.setattr(b2c.os, "name", system)
        code = b2c._start(["main.py", *args])
    assert code == 1 and bool(asked) is waits


def test_old_python_is_explained(monkeypatch, capsys):
    text = (ROOT / "main.py").read_text(encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _text: "")
    with monkeypatch.context() as patch:
        patch.setattr(sys, "version_info", (3, 8, 1))
        with pytest.raises(SystemExit):
            exec(text[:text.index("# SDNA parser")], {"__name__": "__main__"})
    assert "needs Python 3.10" in capsys.readouterr().out


def test_help_and_version():
    assert b2c.__version__ in cli("--version").stdout
    text = cli("--help").stdout
    for option in ("--info", "--no-uvs", "--readable"):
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


# ------------------------------------------------------- reduced meshes
def _uv_sphere(rings, seg, r=1.0):
    pts = [(0.0, 0.0, r)]
    for i in range(1, rings):
        th = math.pi * i / rings
        for j in range(seg):
            ph = 2 * math.pi * j / seg
            pts.append((r * math.sin(th) * math.cos(ph),
                        r * math.sin(th) * math.sin(ph), r * math.cos(th)))
    pts.append((0.0, 0.0, -r))
    faces = [[0, 1 + j, 1 + (j + 1) % seg] for j in range(seg)]
    for i in range(rings - 2):
        a, b = 1 + i * seg, 1 + (i + 1) * seg
        for j in range(seg):
            faces.append([a + j, b + j, b + (j + 1) % seg, a + (j + 1) % seg])
    bottom, base = len(pts) - 1, 1 + (rings - 2) * seg
    faces += [[bottom, base + (j + 1) % seg, base + j] for j in range(seg)]
    return pts, faces


def _area(verts, polys):
    total = 0.0
    for p in polys:
        a = verts[p[0]]
        for k in range(1, len(p) - 1):
            b, c = verts[p[k]], verts[p[k + 1]]
            u = [b[i] - a[i] for i in range(3)]
            w = [c[i] - a[i] for i in range(3)]
            total += 0.5 * math.sqrt(sum(x * x for x in (
                u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2],
                u[0] * w[1] - u[1] * w[0])))
    return total


@pytest.mark.parametrize("target, radius, area", [(800, 0.99, 0.98),
                                                  (300, 0.98, 0.97)])
def test_reduced_sphere_keeps_its_shape(target, radius, area):
    """Measured: at 300 of 2500 vertices the radius stays within 1 % and the
    surface within 3 %. A reduction that drifts would show here."""
    points, faces = _uv_sphere(40, 64)
    verts, polys = b2c._decimate_geometry(points, faces, None, None, [],
                                          target)[:2]
    assert 0 < len(verts) <= target
    assert min(math.sqrt(sum(c * c for c in v)) for v in verts) >= radius
    assert _area(verts, polys) >= area * _area(points, faces)


_FUZZ_BASE = None


def _fuzz_base():
    global _FUZZ_BASE
    if _FUZZ_BASE is None:
        raw = (ROOT / "tests" / "files" / "old_file.blend").read_bytes()
        _FUZZ_BASE = b2c.decompress_blend(raw)
    return _FUZZ_BASE


def _mutate(rng, data):
    data = bytearray(data)
    for _ in range(rng.randint(1, 8)):
        i = rng.randrange(len(data))
        pick = rng.random()
        if pick < 0.6:
            data[i] = rng.randrange(256)
        elif pick < 0.8:
            data[i:i + 4] = rng.randrange(2 ** 32).to_bytes(4, "little")
        else:
            del data[i:i + rng.randint(1, 64)]
    return bytes(data)


def test_damaged_blend_files_are_refused_politely():
    """Random damage to a real file: the reader may refuse it, and must
    say why with BlendExportError, never with another exception."""
    rng = random.Random(20261225)
    refused = 0
    for _ in range(150):
        try:
            b2c.analyze_blend(_mutate(rng, _fuzz_base()), filename="f.blend")
        except b2c.BlendExportError:
            refused += 1
    assert refused > 0  # the damage is really there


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


def _rle_frame(blocks, size_bytes, block_size=131072):
    """A zstd frame of `blocks` run-length blocks of one byte each. With
    size_bytes, the header declares that (one-byte) content size, else none.
    Small files that decode to much more: the decompression bomb."""
    head = (b"\x28\xb5\x2f\xfd" + bytes([0x20, size_bytes]) if size_bytes
            is not None else b"\x28\xb5\x2f\xfd\x00\x00")
    out = bytearray(head)
    for i in range(blocks):
        last = 1 if i == blocks - 1 else 0
        out += (last | (1 << 1) | (block_size << 3)).to_bytes(3, "little")
        out += b"A"
    return bytes(out)


def test_zstd_frame_larger_than_it_says():
    # declares 1 byte, decodes to 25 MB: refused while it grows
    with pytest.raises(b2c._PzError):
        b2c._pzstd_decompress(_rle_frame(200, 1))


def test_zstd_without_size_is_kept_within_the_limit(monkeypatch):
    monkeypatch.setattr(b2c, "_MAX_UNPACKED", 4 * 1024 * 1024)
    with pytest.raises(b2c.BlendExportError):
        b2c._pzstd_decompress(_rle_frame(200, None))


def test_zstd_file_that_expands_is_refused(monkeypatch):
    monkeypatch.setattr(b2c, "_MAX_UNPACKED", 4 * 1024 * 1024)
    with pytest.raises(b2c.BlendExportError):
        b2c.decompress_blend(_rle_frame(200, 1))


def test_zstd_block_larger_than_the_format_allows():
    with pytest.raises(b2c._PzError):
        b2c._pzstd_decompress(_rle_frame(1, 1, block_size=200000))


# ------------------------------------------------------------------ server
@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(b2c, "_SINGLE_MAX_UPLOAD", 3 * 1024 * 1024)
    monkeypatch.setattr(b2c._SingleHandler, "log_message", lambda *a: None)
    srv = b2c._ThreadingHTTPServer(("127.0.0.1", 0), b2c._SingleHandler)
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


def test_the_page_comes_packed_for_browsers_that_take_it(server):
    import gzip
    plain = request(server, "GET", "/")[1]
    for _ in range(2):  # the second visit uses the packed page again
        con = http.client.HTTPConnection("127.0.0.1", server.server_port,
                                         timeout=20)
        con.request("GET", "/", headers={"Accept-Encoding": "gzip"})
        answer = con.getresponse()
        body = answer.read()
        con.close()
        assert answer.getheader("Content-Encoding") == "gzip"
        assert gzip.decompress(body) == plain


def test_a_failed_part_is_named_and_traced(monkeypatch, capsys):
    exp = b2c.BlendExporter(b"", filename="x.blend", options={})
    try:
        raise ValueError("boom")
    except ValueError as e:
        exp._failed("A material could not be read: boom", e)
        exp._failed("A material could not be read: boom", e)  # once only
    assert exp.warnings == ["A material could not be read: boom"]
    assert "Traceback" not in capsys.readouterr().err  # no debug switch
    monkeypatch.setenv("BLEND2CODE_DEBUG", "1")
    try:
        raise ValueError("boom")
    except ValueError as e:
        exp._failed("again", e)
    assert "Traceback" in capsys.readouterr().err


def test_nearest_matching_of_rounded_vertices():
    real = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
    # rounding at the 4th decimal is accepted, a far vertex is not
    assert b2c._nearest_matching(real, [(1e-4, 0.0, 0.0), (1.0, 0.0, 1e-4),
                                        (0.0, 1.0, 0.0)]) == [0, 1, 2]
    assert b2c._nearest_matching(real, [(0.5, 0.5, 0.5)]) is None
    # each real vertex is used once
    assert b2c._nearest_matching(real, [(0.0, 0.0, 0.0),
                                        (0.0, 0.0, 0.0)]) is None


def test_vertex_budget_is_kept_even_when_it_is_tiny():
    """Ten meshes and a budget of 5: the shares must not add up to 10."""
    sizes = [(f"m{i}", 100 * (i + 1)) for i in range(10)]
    shares = b2c._vertex_shares(sizes, 5)
    assert sum(shares.values()) == 5
    assert {n for n, v in shares.items() if v} == {f"m{i}" for i in range(5, 10)}
    assert sum(b2c._vertex_shares(sizes, 0).values()) == 0
    # a budget that is large enough is shared as before: never over it, and
    # the rounding down leaves at most one vertex per mesh unused
    used = sum(b2c._vertex_shares(sizes, 50).values())
    assert 50 - len(sizes) <= used <= 50


def test_a_fraction_of_a_megabyte_is_a_limit():
    """0.005 MB used to be read as 0, which means no limit at all."""
    data = (ROOT / "tests" / "files" / "rig.blend").read_bytes()
    code, stats = b2c.export_blend_to_code(
        data, filename="rig.blend", options={"max_output_mb": 0.005})
    assert stats["output_limit_mb"] == 0.005
    assert any(w.startswith("Output limited to 0.005 MB")
               for w in stats["warnings"])
    # and the default is still a whole number of megabytes
    _code, stats = b2c.export_blend_to_code(data, filename="rig.blend",
                                            options={})
    assert stats["output_limit_mb"] == 25


def test_pages(server):
    assert request(server, "GET", "/")[0] == 200
    assert request(server, "HEAD", "/")[0] == 200
    page = request(server, "GET", "/")[1].decode()
    assert 'id="tutorialBtn"' in page and "Pack Resources" in page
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


@pytest.mark.parametrize("path", ["/api/analyze", "/api/convert"])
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
            ({"Origin": "null"}, 403),
            ({"Sec-Fetch-Site": "cross-site"}, 403),
            ({"Sec-Fetch-Site": "same-site"}, 403),
            ({"Sec-Fetch-Site": "same-origin"}, 200),
            ({"Origin": f"http://{own}"}, 200)):
        assert request(server, "POST", "/api/edits", b"{}",
                       headers)[0] == status
    # a link to the page works, its data are only for the page itself
    link = {"Sec-Fetch-Site": "cross-site"}
    assert request(server, "GET", "/", headers=link)[0] == 200
    assert request(server, "GET", "/api/convert/status?id=x",
                   headers=link)[0] == 403


def test_page_allows_only_its_own_script(server):
    with socket.create_connection(("127.0.0.1", server.server_port)) as con:
        con.sendall(b"HEAD / HTTP/1.1\r\nHost: localhost\r\n"
                    b"Connection: close\r\n\r\n")
        head = b""
        while part := con.recv(65536):
            head += part
    head = head.decode()
    assert "default-src 'none'" in head and "unsafe-eval" not in head
    assert "Python" not in head and "X-Frame-Options: DENY" in head
    page = request(server, "GET", "/")[1]
    assert page.count(b"<script") == 1 and not re.search(
        rb"<[^>]+ on\w+=|https?://(?!www\.w3\.org)", page)
    script = page.partition(b"<script>")[2].partition(b"</script>")[0]
    assert base64.b64encode(hashlib.sha256(script).digest()).decode() in head


def test_only_this_computer_can_reach_the_page(monkeypatch):
    where = []

    class Server:
        server_port = 8123

        def __init__(self, address, _handler):
            where.append(address)

        def serve_forever(self):
            pass

        server_close = serve_forever
    monkeypatch.setattr(b2c, "_ThreadingHTTPServer", Server)
    assert b2c._single_serve(8123, open_browser=False) == 0
    assert where == [("127.0.0.1", 8123)]
    assert cli("8123", "--host", "0.0.0.0").returncode == 2


@pytest.mark.parametrize("text, found", [
    ("__import__('os').system('x')", True), ("bpy.ops.wm.quit()", True),
    ("var.__class__", True), ("open('x')", True), ("os.getcwd()", True),
    ("var * 2 + sin(frame)", False), ("open + my__var", False),
    ("bpy.context.scene.frame_current / 5", False)])
def test_drivers_with_code_are_named(text, found):
    assert bool(b2c.DRIVER_CODE.search(text)) is found


def test_job_ids_cannot_be_guessed(server):
    ids = {json.loads(request(server, "POST", "/api/convert", b"x")[1])["job"]
           for _ in range(6)}
    assert len(ids) == 6 and all(len(i) >= 20 for i in ids)
    assert request(server, "GET", "/api/convert/status?id=job1")[0] == 404


def test_waiting_files_are_limited(server, monkeypatch):
    monkeypatch.setattr(b2c, "_JOBS", {})
    monkeypatch.setattr(b2c, "_MAX_WAITING", 2)
    with b2c._SINGLE_LOCK:  # as if a large file is being converted
        found = [request(server, "POST", "/api/convert", b"x")
                 for _ in range(4)]
    assert [status for status, _text in found] == [200, 200, 503, 503]
    assert "waiting" in json.loads(found[3][1])["error"]


def test_damaged_requests_are_answered(server):
    rig = (ROOT / "tests" / "files" / "rig.blend").read_bytes()
    scene = json.loads(request(
        server, "POST", "/api/analyze", rig)[1])["scene_preview"]
    assert request(server, "GET", "/api/preview/image?id="
                   + scene["id"] + "&n=" + "9" * 5000)[0] == 404
    assert request(server, "POST", "/api/edits", b"[" * 100000)[0] == 400


def test_answers_without_infinite_numbers():
    found = b2c._finite({"a": [1.5, float("nan")], "b": (float("inf"), "x")})
    assert json.loads(json.dumps(found, allow_nan=False)) == {
        "a": [1.5, 0.0], "b": [0.0, "x"]}


# ------------------------------------------------------------- damaged files
class Item:
    """Item of a list; the next one is read again each time, as in a file."""
    def __init__(self, places, at):
        self.places, self._blk_off = places, at

    @property
    def next(self):
        after = self.places[self._blk_off]
        return after and Item(self.places, after)

    @property
    def base(self):
        return self


@pytest.mark.parametrize("places, found", [
    ({1: 2, 2: 3, 3: None}, [1, 2, 3]), ({1: 2, 2: 3, 3: 2}, [1, 2, 3]),
    ({1: 1}, [1])])
def test_lists_that_lead_back_into_themselves(places, found):
    first = Item(places, 1)
    assert [i._blk_off for i in b2c.walk_linked(first, 50)] == found
    assert [i._blk_off for i in b2c.linked_by(
        types.SimpleNamespace(first=first), "base")] == found


def test_bone_collections_inside_each_other():
    def item(name, first, count):
        return types.SimpleNamespace(
            name=name, child_index=first, child_count=count, flags=1,
            bones=None, prop=None, next=None)
    items = [item(b"A", 1, 1), item(b"B", 0, 1), item(b"C", 2, 1),
             item(b"D", 4, 2 ** 31 - 1), item(b"E", -5, 0)]
    for one, after in zip(items, items[1:]):
        one.next = after
    found = b2c.BlendExporter(b"")._bone_collections(types.SimpleNamespace(
        collections=types.SimpleNamespace(first=items[0])))
    parents = [row[1] for row in found]
    assert parents[2:] == [None, None, 3]
    assert parents[:2] in ([None, 0], [1, None])


@pytest.mark.parametrize("number", ["9" * 5000, "\u00b2", "-1", "x", ""])
def test_numbers_of_a_request(server, number):
    path = ROOT / "tests" / "files" / "rig.blend"
    found = convert(server, path.read_bytes(), "?targetverts="
                    + urllib.parse.quote(number) + "&maxoutputmb="
                    + urllib.parse.quote(number))
    assert found["state"] == "done"


def test_picture_that_fills_the_memory(monkeypatch):
    monkeypatch.setattr(b2c, "MAX_PIXELS", 100000)
    data = png(b"\0" * 301 * 4000, 100)
    assert unpack(b2c._packed_file(data)) == data
    assert b2c._packed_file(data)[0] == "0"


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


def convert(server, data, query=""):
    job = json.loads(request(server, "POST", "/api/convert" + query, data)[1])
    for _ in range(600):
        found = json.loads(request(
            server, "GET", "/api/convert/status?id=" + job["job"])[1])
        if found["state"] != "running":
            return found
        time.sleep(0.05)
    raise TimeoutError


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
    codes = [convert(server, path.read_bytes(), query)["code"]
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


# ------------------------------------------------------- the preview's camera
def camera_preview(drivers=(), **cam_fields):
    """A preview of a scene with one camera, without Blender."""
    info = {"name": "Camera", "bpy_type": "CAMERA", "data_name": "Cam",
            "data_class": "Camera", "loc": (5.0, -8.0, 4.0),
            "rot": (1.1, 0.0, 0.6), "quat": (1.0, 0.0, 0.0, 0.0), "rotmode": 1,
            "scale": (1.0, 1.0, 1.0), "dloc": (0.0, 0.0, 0.0),
            "drot": (0.0, 0.0, 0.0), "dsize": (1.0, 1.0, 1.0), "props": {},
            "idprops": {}, "drivers": {}, "parent_name": None,
            "constraints": [], "fields": {}}
    info["fields"] = cam_fields
    info["drivers"] = list(drivers)
    exp = types.SimpleNamespace(
        meshes={}, objects_info=[info], actions={},
        scenes_info=[{"name": "Scene", "camera": "Camera", "res_x": 1920,
                      "res_y": 1080, "frame_start": 1, "frame_end": 250,
                      "current": True, "view_layers": [{}], "idprops": {}}],
        cameras={"Cam": {"name": "Cam", "fields": {}, "props": {
            "lens": 50.0, "sensor_x": 36.0, "type": 0, "sensor_fit": 0,
            "ortho_scale": 6.0}}},
        warnings=[], curves={}, gp_data={}, armatures={}, materials={},
        node_groups={}, images={}, texts={}, scenes={}, collections={},
        worlds={}, fonts={}, sounds={}, particles={}, lights={},
        lattices={}, metaballs={}, pointclouds={}, volumes={}, greases={},
        speakers={}, probes={}, movieclips={}, masks={}, cachefiles={})
    view = b2c.ScenePreview(exp)
    view.marks = [({"n": "Camera", "k": "CAMERA"}, ())]
    view._live = {0}
    return view


def world_of(view, changes):
    return b2c._Motion(view, None, view._changes(changes)).world("Camera")


def test_camera_turn_keeps_the_eye_and_turns_by_the_angle():
    """The camera view of the page turns the camera itself: its place stays
    and its direction is the old one, turned around the world's up."""
    view = camera_preview()
    before = world_of(view, {})
    state = view.state(None, {}, cam={"name": "Camera",
                                      "turn": [[0.0, 0.0, 1.0], 0.3]})
    after = world_of(view, dict(state["set"]))
    turn = b2c._axisangle_mat([0.0, 0.0, 1.0], 0.3)
    want = b2c._m4_mul(turn, before)
    for row in range(3):
        assert abs(after[row][3] - before[row][3]) < 1e-9  # the eye stays
        for column in range(3):
            assert abs(after[row][column] - want[row][column]) < 1e-9


def test_camera_move_keeps_the_direction():
    view = camera_preview()
    before = world_of(view, {})
    state = view.state(None, {}, cam={"name": "Camera", "by": [1.0, 2.0, 3.0]})
    after = world_of(view, dict(state["set"]))
    for row in range(3):
        assert abs(after[row][3] - before[row][3] - (1, 2, 3)[row]) < 1e-9
        for column in range(3):
            assert abs(after[row][column] - before[row][column]) < 1e-9


@pytest.mark.parametrize("rotmode", [0, 1, 2])  # quaternion, XYZ, XZY
def test_camera_turn_in_every_rotation_mode(rotmode):
    view = camera_preview()
    view.objects["Camera"]["rotmode"] = rotmode
    view.objects["Camera"]["quat"] = (0.8525, 0.5227, 0.0, 0.0)
    before = world_of(view, {})
    state = view.state(None, {}, cam={"name": "Camera",
                                      "turn": [[0.3, 0.9, -0.2], 0.37]})
    after = world_of(view, dict(state["set"]))
    want = b2c._m4_mul(b2c._axisangle_mat([0.3, 0.9, -0.2], 0.37), before)
    for row in range(3):
        assert abs(after[row][3] - before[row][3]) < 1e-9
        for column in range(3):
            assert abs(after[row][column] - want[row][column]) < 1e-8


def test_a_locked_camera_keeps_what_is_locked():
    view = camera_preview(lock_location=(1, 1, 0))
    state = view.state(None, {}, cam={"name": "Camera",
                                      "by": [1.0, 1.0, 1.0]})
    paths = {json.loads(k)[2] for k in state["set"]}
    assert paths == {"location"}
    assert json.dumps(["OBJECT", "Camera", "location", 2]) in state["set"]
    assert json.dumps(["OBJECT", "Camera", "location", 0]) not in state["set"]
    # a driver wins over a wish as well
    view = camera_preview(drivers=[
        {"rna_path": "rotation_euler", "array_index": 0}])
    state = view.state(None, {}, cam={"name": "Camera",
                                      "turn": [[1.0, 0.0, 0.0], 0.4]})
    assert json.dumps(["OBJECT", "Camera", "rotation_euler", 0]) not in state["set"]


@pytest.mark.parametrize("wish, expected", [
    (None, None), ("Camera", None), ([], None), ({}, None),
    ({"name": 5, "by": [1, 0, 0]}, None),
    ({"name": "Camera"}, None),
    ({"name": "Camera", "by": [1, 2]}, None),
    ({"name": "Camera", "by": ["x", 0, 0]}, None),
    ({"name": "Camera", "by": [float("nan"), 0, 0]}, None),
    ({"name": "Camera", "by": [float("inf"), 0, 0]}, None),
    ({"name": "Camera", "turn": []}, None),
    ({"name": "Camera", "turn": [[0, 0], 1]}, None),
    ({"name": "Camera", "turn": [[0, 0, 0], 1]}, None),
    ({"name": "Camera", "turn": [[0, 0, 1], float("nan")]}, None),
    ({"name": "Camera", "turn": [[0, 0, 1], "x"]}, None),
    ({"name": "Camera", "turn": "x"}, None),
])
def test_a_wish_that_is_not_one_is_dropped(wish, expected):
    assert b2c._wish(wish) is expected


def test_a_wish_is_kept_small():
    wish = b2c._wish({"name": "C" * 500, "by": [1e308, -1e308, 0]})
    assert len(wish["name"]) == 200
    assert wish["by"] == [b2c._MAX_MOVE, -b2c._MAX_MOVE, 0.0]
    assert b2c._wish({"name": "Camera", "turn": [[0, 0, 1], 1e308]})["turn"][1] \
        == b2c._MAX_MOVE
    # the drag of an object has no name
    assert b2c._wish({"by": [1, 0, 0]}, False) == {"by": [1.0, 0.0, 0.0]}
    assert b2c._wish({"name": "Camera", "by": [1, 0, 0]}, False) == {
        "by": [1.0, 0.0, 0.0]}


# --------------------------------------------------------- jobs of the server
def test_analyze_runs_as_a_job_with_its_progress(server):
    data = (ROOT / "tests" / "files" / "rig.blend").read_bytes()
    status, body = request(server, "POST", "/api/analyze?job=1", data,
                           {"X-Filename": "rig.blend"})
    assert status == 200
    job = json.loads(body)["job"]
    progress, seen = -1, []
    for _ in range(400):
        status, body = request(server, "GET", f"/api/analyze/status?id={job}")
        assert status == 200
        found = json.loads(body)
        seen.append(found.get("progress"))
        assert found.get("progress") >= progress  # never back
        progress = found["progress"]
        assert found["state"] in ("running", "done", "error")
        if found["state"] != "running":
            break
        time.sleep(0.02)
    assert found["state"] == "done" and found["progress"] == 100
    assert found["stage"]
    assert found["result"]["scene_preview"]["id"]
    assert request(server, "GET", "/api/analyze/status?id=nope")[0] == 404


def test_a_job_that_is_not_there_is_not_there():
    assert b2c._job_update("nope", progress=5) is None


def test_the_page_javascript_parses(tmp_path):
    """The page is one long string: a broken script is only seen in a
    browser. node is not needed to run this program, so it may be missing."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = re.search(r"<script>(.*)</script>", b2c._PAGE, re.S).group(1)
    path = tmp_path / "page.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run([node, "--check", str(path)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


# ------------------------------------------------- the script that comes out
@pytest.mark.parametrize("name", ["rig.blend", "old_file.blend"])
@pytest.mark.parametrize("mode", ["everything", "chat", "compact",
                                  "reconstruct"])
def test_the_script_is_python(name, mode):
    """Whatever the options are, the script has to be valid Python: only a
    Blender would run it, and that may not be here."""
    data = (ROOT / "tests" / "files" / name).read_bytes()
    code, stats = b2c.export_blend_to_code(
        data, filename=name,
        options={"preview": False, "max_verts": b2c._SINGLE_MODES[mode],
                 "compact": mode == "compact", "reconstruct": mode == "reconstruct",
                 "include_animation": True, "embed_geometry": True,
                 "embed_images": True})
    assert stats["code_chars"] == len(code) > 0
    compile(code, name + ".py", "exec")  # syntax only: it is not run here


def test_what_is_turned_off_is_not_in_the_script():
    data = (ROOT / "tests" / "files" / "rig.blend").read_bytes()
    full, _ = b2c.export_blend_to_code(data, filename="rig.blend",
                                       options={"preview": False})
    for option in ("include_animation", "include_nodes", "include_texts"):
        code, _ = b2c.export_blend_to_code(
            data, filename="rig.blend", options={"preview": False, option: False})
        assert len(code) <= len(full)
        compile(code, "rig.py", "exec")


# -------------------------------------------------------------------- zstd
def zstandard_or_skip():
    try:
        import zstandard
    except ImportError:  # the program itself does not need it
        pytest.skip("zstandard is not installed")
    return zstandard


@pytest.mark.parametrize("payload", [
    b"", b"a", b"hello hello hello hello", bytes(range(256)) * 40,
    b"\0" * 100000, os.urandom(70000), (b"blender" * 20000)[:150000],
])
def test_our_zstd_matches_the_real_one(payload):
    """The decoder here is its own: compare it with the reference for frames
    that are written in the same way."""
    zs = zstandard_or_skip()
    frame = zs.ZstdCompressor(level=3).compress(payload)
    assert b2c._pzstd_decompress(frame) == payload


def test_our_zstd_reads_what_the_real_one_writes():
    zs = zstandard_or_skip()
    for level in (1, 3, 19):
        for size in (0, 1, 1000, 300000):
            payload = os.urandom(size // 2) + b"7" * (size - size // 2)
            frame = zs.ZstdCompressor(level=level).compress(payload)
            assert b2c._pzstd_decompress(frame) == payload


def test_the_answer_says_where_the_camera_is_now():
    """The page looks through the place that comes back, so the picture
    follows the camera even when its mark is not in the scene items."""
    view = camera_preview()
    before = [v for row in world_of(view, {})[:3] for v in row]
    state = view.state(None, {}, cam={"name": "Camera",
                                      "turn": [[0.0, 0.0, 1.0], 0.3]})
    assert len(state["cam"]) == 12
    assert state["cam"][3::4] == pytest.approx(before[3::4])  # the eye stays
    # the name alone asks where it is, without moving it
    quiet = view.state(None, dict(state["set"]), cam={"name": "Camera"})
    assert quiet["cam"] == pytest.approx(state["cam"]) and "set" not in quiet
    # ... and without a wish the answer stays as small as it was
    assert "cam" not in view.state(None, {})
    assert "cam" not in view.state(None, {}, cam={"name": "Nope",
                                                 "by": [1.0, 0.0, 0.0]})


def page_function(name):
    """The source of one function of the page script, by counting braces."""
    script = re.search(r"<script>(.*)</script>", b2c._PAGE, re.S).group(1)
    at = script.index("function %s(" % name)
    depth, i = 0, script.index("{", at)
    while True:
        depth += {"{": 1, "}": -1}.get(script[i], 0)
        if depth == 0:
            return script[at:i + 1]
        i += 1


def test_the_page_turns_the_camera_as_it_drags(tmp_path):
    """The turn of a drag is worked out in the page and applied on the
    server: together they have to do what a drag of the view itself does."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = tmp_path / "turn.js"
    script.write_text(
        "\n".join(page_function(n) for n in ("norm", "axisAngle", "camTurnBy"))
        + """
var data = { camera: { name: 'Camera', free: 63 } }, camPull = null;
function camFree(){ return true; }
function ask(){}
var out = [];
[[30,0],[-30,0],[0,25],[40,-35],[-120,60],[-400,-300]].forEach(function(d){
  camPull = null;
  camTurnBy(-d[0]*0.01, -d[1]*0.01, {}, 0.6, 0.4708);
  out.push([d[0], d[1], camPull.turn]);
});
console.log(JSON.stringify(out));
""", encoding="utf-8")
    result = subprocess.run([node, str(script)], capture_output=True,
                            text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    drags = json.loads(result.stdout)
    assert len(drags) == 6

    view = camera_preview()
    before = world_of(view, {})

    def angles(world):
        back = [row[2] for row in world]
        return (math.atan2(back[0], -back[1]),
                math.asin(max(-1.0, min(1.0, back[2]))))

    az0, el0 = angles(before)
    for dx, dy, turn in drags:
        state = view.state(None, {}, cam={"name": "Camera", "turn": turn})
        after = world_of(view, dict(state["set"]))
        az, el = angles(after)
        # the eye does not move, only the way it looks
        assert after[0][3] == pytest.approx(before[0][3])
        assert after[1][3] == pytest.approx(before[1][3])
        assert after[2][3] == pytest.approx(before[2][3])
        # the angles that a drag of the view itself would give it
        off = (az - (az0 - dx * 0.01) + math.pi) % (2 * math.pi) - math.pi
        assert off == pytest.approx(0.0, abs=1e-5)
        assert el == pytest.approx(max(-1.5, min(1.5, el0 + dy * 0.01)),
                                   abs=1e-5)


def test_unused_packing_jobs_are_cancelled_when_generation_fails(monkeypatch):
    # Without bpy: stand in for the slow packer and a failing generation.
    exporter = b2c.BlendExporter.__new__(b2c.BlendExporter)
    exporter.images = {f"img{i}": {"packed": b"x" * 100} for i in range(60)}
    exporter.fonts, exporter.sounds = {}, {}
    exporter.options = {"small": True, "embed_images": True}

    def slow_pack(self, data):
        time.sleep(0.02)
        return "packed"
    monkeypatch.setattr(b2c.BlendExporter, "_pack_file", slow_pack)

    def failing(self):
        self._pack_files()
        raise RuntimeError("boom")
    monkeypatch.setattr(b2c.BlendExporter, "_generate_code", failing)

    with pytest.raises(RuntimeError, match="boom"):
        exporter.generate_code()
    assert exporter._pack_pool is None
    jobs = [info["small"] for info in exporter.images.values()]
    assert any(job.cancelled() for job in jobs)
    time.sleep(0.5)  # the jobs that were running finish; nothing new starts
    ran = [job for job in jobs if job.done() and not job.cancelled()]
    assert len(ran) < len(jobs)  # the cancelled ones never started

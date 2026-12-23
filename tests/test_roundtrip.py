"""Convert Blender files, run the generated script, compare the results.

Needs the `bpy` package (pip install bpy), skipped without it.
"""

import contextlib
import io
import pathlib
import sys

import pytest

pytest.importorskip("bpy")
import bpy  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import main as b2c  # noqa: E402
import scenes  # noqa: E402


def convert(tmp_path, **options):
    path = tmp_path / "scene.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(path), check_existing=False,
                                relative_remap=False)
    return b2c.export_blend_to_code(path.read_bytes(), path.name, options)


def run(code):
    """Run a generated script; returns what it printed."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(code, "generated.py", "exec"), {"__name__": "__main__"})
    return out.getvalue()


def differences(before, after):
    return {k: (before.get(k, "missing"), after.get(k, "missing"))
            for k in {**before, **after} if before.get(k) != after.get(k)}


@pytest.mark.parametrize("name", list(scenes.SCENES))
@pytest.mark.parametrize("comments", [True, False])
def test_roundtrip(name, comments, tmp_path):
    scenes.SCENES[name]()
    # unused data-blocks are not saved
    for blocks in (bpy.data.materials, bpy.data.worlds, bpy.data.texts):
        for block in blocks:
            block.use_fake_user = True
    code, _stats = convert(tmp_path, comments=comments)
    bpy.ops.wm.open_mainfile(filepath=str(tmp_path / "scene.blend"))
    before = scenes.describe()
    printed = run(code)
    after = scenes.describe()
    diff = differences(before, after)
    assert not diff, "\n".join(f"{k}: {a!r} -> {b!r}" for k, (a, b) in
                               sorted(diff.items())) + "\n" + printed
    assert "Not " not in printed

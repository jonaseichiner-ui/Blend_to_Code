"""Times the main paths of the converter, so that a change which makes one of
them slower shows up. Only the standard library; no Blender needed.

    python tools/bench.py            # median of 5 runs per case
    python tools/bench.py --runs 3

Prints one line per case: name, median seconds, and what was measured. The
numbers depend on the machine: compare runs on the same machine only.
"""

import argparse
import math
import pathlib
import statistics
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as b2c  # noqa: E402


def sphere(rings, seg, r=1.0):
    """A UV sphere: rings * seg vertices, the same shape the tests use."""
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


def cases():
    blend = (ROOT / "tests" / "files" / "old_file.blend").read_bytes()
    points, faces = sphere(120, 128)  # about 15 000 vertices
    yield ("analyze old_file.blend",
           "reading and describing a small real file",
           lambda: b2c.analyze_blend(blend, filename="old_file.blend"))
    yield ("export old_file.blend",
           "the whole conversion to a script",
           lambda: b2c.export_blend_to_code(blend, filename="old_file.blend",
                                            options={}))
    yield ("decimate sphere to 2000",
           "edge collapse of %d vertices" % len(points),
           lambda: b2c._decimate_geometry(points, faces, None, None, [], 2000))
    yield ("decimate sphere to 300",
           "a stronger reduction of the same mesh",
           lambda: b2c._decimate_geometry(points, faces, None, None, [], 300))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args(argv)
    for name, what, run in cases():
        times = []
        for _ in range(max(1, args.runs)):
            start = time.perf_counter()
            run()
            times.append(time.perf_counter() - start)
        print(f"{name:<26} {statistics.median(times):8.3f} s  ({what})")


if __name__ == "__main__":
    main()

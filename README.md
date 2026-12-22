# Blend → Code

[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Blender](https://img.shields.io/badge/Blender-2.80%2B-orange)](https://www.blender.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)
[![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)](#requirements)

**Convert `.blend` files into executable Blender Python (`bpy`) code** — paste the
result into any AI chat, or run it directly in Blender to rebuild your scene.
No Blender installation is needed on the machine that runs the converter.

Everything lives in a single file, `main.py`, with **zero required
dependencies** (Python 3.10+ standard library only). One optional
extra exists: on server start, a missing `zstandard` package is
installed automatically via pip (faster decompression of modern
`.blend` files; disable with `BLEND2CODE_NO_AUTOINSTALL=1`). Just run it:

## Quick start

### Web UI

```bash
python main.py             # starts the server and opens the browser
python main.py 8010        # custom port
python main.py --no-browser
```

Upload a `.blend` file → the analysis appears (version, objects, vertices,
images, animation) together with an interactive 3D preview → pick a scope
and options → **Convert now** → copy or download the generated Python code
and run it in Blender's Scripting workspace.

### CLI

```bash
python main.py scene.blend                                   # Everything scope → stdout
python main.py scene.blend -o out.py                         # write to file
python main.py scene.blend -o out.py --kompakt               # smallest .py
python main.py scene.blend --rekonstruktiv --ohne-kommentare
python main.py scene.blend --target-verts 20000 --weld
python main.py scene.blend --max-output-mb 0                 # unlimited size
python main.py scene.blend --info                            # JSON analysis only, no code
python main.py --benchmark                                   # system check report
python main.py --help
python main.py --version
```

## System check (benchmark)

Not sure how fast your machine converts, or want numbers for a bug report?
Run it from the CLI:

```bash
python main.py --benchmark            # print report
python main.py --benchmark report.txt # write report to a file
```

The report lists OS, Python, CPU, RAM, detected GPU, whether the fast
zstandard module is installed, the current safety limits, and timed runs
(analyze + Everything/Compact exports of a demo .blend if one is placed
next to `main.py` as `demo.blend`, preview downsampling and decimation on
a synthetic 40k-vertex grid). Runtime: a few seconds. Conversion is
CPU-bound pure Python — the GPU is reported for information only and is
not used.

## Scopes

| Scope | What you get |
|---|---|
| **Everything** (max. detail) | Full geometry, no vertex cap — the lossless conversion. |
| **Chat-friendly** (~25k vertices) | Smart proportional reduction that preserves surface coverage and materials; sized for copying into AI chats. |
| **Compact** (~6k vertices) | Geometry rows packed as zlib + Base64 — the smallest `.py` for a given vertex budget. |
| **Reconstructive** | Primitives (cubes, cylinders, UV spheres, …) are detected and re-emitted as Blender primitive calls — by far the shortest code for primitive-based scenes. |

## Options

| Web UI | CLI flag | Effect |
|---|---|---|
| Geometry | *(always on in CLI scopes)* | Include object geometry. |
| Auto-reduce (smart) | `--ohne-auto-reduce` to disable | Proportional per-mesh vertex budget instead of cutting meshes off. |
| Target vertices | `--target-verts N` | Hard vertex budget for the whole file. |
| Weld duplicate vertices | `--weld` | Merge duplicate/near-duplicate vertices (material- and UV-aware). |
| Animation & drivers | — | Actions, f-curves, drivers, shape-key animation. |
| Material nodes | — | Rebuild material node trees (unknown/legacy node types are skipped with a comment). |
| Script texts | — | Blender text datablocks. |
| UV data | `--ohne-uvs` | Include UV layers. |
| Embed images | `--ohne-bilder` | Embed packed images as Base64 (only packed images can be embedded). |
| Comments | `--ohne-kommentare` | Emit section comments and a `# Quelldatei` header. |
| Also save `.blend` when running | `--save-blend` | Generated code also saves the rebuilt file when executed. |
| Limit output to N MB | `--max-output-mb N` | Output-size limiter, default **25 MB** (`0` = unlimited). |

Presets in the UI: **Default**, **Geometry only**, **Minimal (short)**.

### Output-size limiter

The converter first tries your chosen settings at full quality. If the result
exceeds the limit, it retries with proportionally reduced geometry, and — if
that is still not enough — drops, in stages, embedded images → animation →
node detail → texts. The stats panel reports how many attempts were needed
and what was dropped, so the `.py` always fits and you always know what
was traded away.

## Features

- **Direct `.blend` reading** via the vendored [tinyblend](https://github.com/GabeDube/tinyblend)
  SDNA parser — including modern **zstd-compressed** files (Blender 4.x/5.x)
  with a built-in pure-Python decoder. gzip and xz/LZMA variants (and BOM-prefixed
  files) are handled too. Legacy files (e.g. Blender 2.79) work via DNA fallbacks.
- **Geometry:** meshes with materials, UV layers, sharp edges and color
  attributes; curves, font, point clouds, metaballs and lattices as anchors;
  collections; cameras and lights.
- **Mesh data:** armatures with bones, constraints and custom properties;
  shape keys; vertex groups including shared meshes whose objects carry
  different group sets (the mesh is cloned where needed).
- **Modifiers & constraints:** generated natively, including mirror objects,
  boolean targets, array offsets (relative / constant / object) and all
  common constraint types.
- **Geometry Nodes:** geometry node groups are exported as real node trees
  (interface sockets, node defaults, material assignments, nested groups)
  and attached to the corresponding `NODES` modifiers.
- **Grease Pencil:** GP v3 (Blender ≥ 5.0) and legacy GP v2 strokes are
  exported with layers, frames, stroke points and materials.
- **Materials:** node trees rebuilt node by node; packed images embedded.
- **Physics settings:** rigid-body world and bodies, cloth, soft-body and
  particle-system settings are transferred (simulations themselves are not
  baked — they recompute in Blender).
- **Animation:** actions on the modern layered-action API, f-curves with
  per-channel keyframes, drivers, animated shape keys.
- **Parallel extraction:** on larger files the per-object extraction
  runs across all CPU cores in separate processes (results are merged
  in original order — byte-identical output to serial extraction).
  Small files stay serial to avoid process overhead; disable any time
  with `BLEND2CODE_JOBS=0` or `--jobs 0`.
- **Smart decimation:** when a mesh exceeds its vertex budget,
  edge-collapse with topology/material/UV barriers and flip protection
  reduces it while preserving shape and materials (grid clustering
  as fallback for extreme ratios).
- **Interactive preview** in the browser: whole scene or per mesh,
  orbit/zoom/pan, shaded or wireframe. Preview geometry is produced by
  voxel clustering with dual faces, so dense meshes stay solid and small
  objects don't vanish; local Mirror, Array and Subdivision modifiers
  are applied (approximations — the generated code contains the real ones).
  Animated objects (location/rotation/scale, following parent chains)
  can be played back with the play button / frame slider under the
  canvas.

## How it works

1. **Parse** the `.blend` with the SDNA parser (handles raw, gzip, xz/LZMA
   and zstd-compressed files; Blender 5.x uses native attributes, older
   files use the legacy MFace/MLoop layout).
2. **Extract** an intermediate model: meshes, materials/nodes, objects,
   modifiers, constraints, armatures, actions, physics settings.
3. **Reduce** if needed: clustering decimation with material-preserved
   area-greedy fallback, optional vertex welding, proportional budgets.
4. **Generate** plain `bpy` Python code in the chosen scope. The output is
   code only — running it in Blender rebuilds the scene.

## Compatibility & limitations

- Generated code targets the Blender 2.80+ Python API and is tested
  against Blender 4.5 and 5.3.
- A few very old shader node types no longer exist in modern Blender and
  are skipped (noted in the generated code).
- Physics *settings* are transferred; baked simulation caches are not.
- The browser preview is an approximation (modifier stack limited to
  Mirror/Array/Subdivision; animation shows object transforms only, no
  shape keys/drivers) — the generated code is the full fidelity path.
- The whole source file is held in RAM during conversion; very large
  scenes (100 MB+) want a machine with plenty of memory (16–32 GB
  recommended). Converting the 15 MB example above takes a few seconds.

## Configuration (environment variables)

Safety limits can be tuned without code changes:

| Variable | Default | Effect |
|---|---|---|
| `BLEND2CODE_MAX_INPUT_MB` | `1024` | Maximum accepted upload size (MB) in the web server. |
| `BLEND2CODE_ANALYZE_MAX_VERTS` | `1500000` | Vertex budget for preview extraction during analysis. |
| `BLEND2CODE_NO_AUTOINSTALL` | *(unset)* | Set to `1` to disable the automatic `zstandard` pip install on server start. |
| `BLEND2CODE_JOBS` | all cores | Worker processes for parallel object extraction on large files (`0`/`off` = serial; CLI: `--jobs N`). |
| `BLEND2CODE_MP_MIN_BYTES` | `4000000` | Minimum file size for parallel extraction (below that, process overhead would dominate). |

Example (larger machine, local use only):

```bash
BLEND2CODE_MAX_INPUT_MB=4096 BLEND2CODE_ANALYZE_MAX_VERTS=8000000 python main.py
```

## Requirements

- Python 3.10+ — that's it. No packages required.
- Optional, for faster zstd decompression: `zstandard` — installed
  automatically via pip when the web server starts (or manually with
  `pip install zstandard`). A pure-Python decoder is built in and used
  automatically as fallback.

## Credits

- SDNA parser: [tinyblend](https://github.com/GabeDube/tinyblend) by
  Gabriel Dube (MIT), vendored in `main.py` — see the comment at the top
  of the parser section and `LICENSE`.
- Everything else: this project.

## License

[MIT](LICENSE)

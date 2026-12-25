# Architecture

One file, no dependencies, two jobs: turn a `.blend` into a Python script, and
show the file in a browser. This page explains how `main.py` is laid out, how
the parts talk to each other, and which rules must not be broken when changing
something. Line numbers are of version 1.14.1 and move with every change; the
banner names do not.

```
             .blend bytes
                  │
        ┌─────────▼──────────┐
        │  SDNA parser       │  tinyblend, vendored (MIT)
        │  BlendFile         │  raw / gzip / zstd, 32 and 64 bit, LSB and MSB
        └─────────┬──────────┘
                  │  structs of the file
        ┌─────────▼──────────┐   field maps (generated, see tools/)
        │  Exporter          │   .blend → plain data (meshes, objects, actions)
        │                    │
        ├───► analysis ──────┼──► JSON for the page (`analyze_blend`)
        ├───► preview ───────┼──► what the 3D viewer shows (`scene_preview`)
        └───► code ──────────┼──► the Python script (`export_blend_to_code`)
                  │
        ┌─────────▼──────────┐
        │  Web UI + server   │   one page, one small HTTP API, jobs in threads
        └────────────────────┘
```

## The sections of `main.py`

| Lines | Banner | What it is |
|---|---|---|
| 1–40 | header | docstring, imports (standard library only), license of the vendored parser |
| 41–963 | `SDNA parser: tinyblend` | reads the blocks of a `.blend`; owns `BlendFile` |
| 964–24 179 | `Exporter: .blend → bpy code` | everything that understands Blender data |
| 3 132–9 889 | `BEGIN GENERATED FIELD MAPS` | tables of which struct field holds which property |
| 20 499–20 615 | `_Formula` | the small expression language of drivers (no `eval`) |
| 20 616–21 588 | `_Motion` | where a bone, an object or the camera is at a frame |
| 21 589–23 681 | `ScenePreview` | what the 3D viewer shows, and the sliders that change it |
| 23 682–24 179 | the preview's jobs, `analyze_blend`, `export_blend_to_code` | the three public doors |
| 24 180–27 918 | `Embedded web interface` | the page as one string, the tutorial steps and photos |
| 27 919–end | `Web server` | the HTTP API, the jobs, the command line |

## Data flow

1. **Read.** `BlendFile(path_or_bytes)` parses the block list. Compressed files
   are decompressed first (`decompress_blend`, with a small cache: the analysis
   and the conversion of the same file decode it once).
2. **Extract.** `export_blend_to_code` builds an *exporter* object (`exp`) that
   reads Blender data through the generated field maps. Nothing in this step
   creates Blender data: it is plain Python tuples and dicts.
3. **Three ways out of the same data:**
   - `analyze_blend(...)` → counts, warnings, what is in the file, plus
     `scene_preview` for the page.
   - `scene_preview(exp)` → `ScenePreview.build()` → JSON for the viewer.
   - `export_blend_to_code(...)` → the script, plus `stats` for the page.

Because the preview and the script come from the same `exp`, they cannot
disagree about the file. The preview may leave things out (modifiers it cannot
rebuild, curves it simplifies); `scene["notes"]` lists exactly that.

## The three rules

1. **Standard library only.** Nothing may be imported that is not in the
   standard library of Python 3.10. Optional packages are allowed only when
   they are tried inside a `try` (`zstandard` for speed, `bpy` for the tests).
2. **One file.** The program is `main.py`. Docs, tests and tools live next to
   it, but the program must keep working when only `main.py` is copied around.
3. **The generated block is generated.** Between `BEGIN GENERATED FIELD MAPS`
   and `END GENERATED FIELD MAPS` nothing is written by hand; the tables come
   from `tools/generate_field_maps.py`, which probes a real Blender.

## The preview and the script stay in sync

The page can move objects, bones and the camera. That is not a second model of
the scene:

1. Every change is a channel: `["OBJECT", name, path, index] → value`
   (`["KEY", ...]` for shape keys, `["BONE", ...]` for bone channels).
2. `POST /api/preview/state` sends the channels of the page and gets back the
   new places. `ScenePreview.state()` builds a `_Motion` from them, which is
   the same evaluation the exporter uses.
3. `POST /api/edits` stores the channels and returns an id; the page adds
   `?edits=<id>` to the conversion. `apply_edits(exp, changes)` writes them
   into `exp` and returns a function that takes them back out.
4. The script therefore contains what the user moved, without the exporter
   knowing anything about the page.

Moving with the mouse (`pull`, `cam`) is solved on the server: the page sends
either a way in the world (`{"by": [x, y, z]}`) or a turn
(`{"turn": [[x, y, z], angle]}`), and `ScenePreview._pulled` converts it into
channel values. That is where the rotation mode (quaternion, XYZ, XZY), the
locks, the drivers and the parent of an object are known.

## The HTTP API

Everything is JSON except uploads (raw bytes) and pictures. The server listens
on `127.0.0.1` only and refuses other origins.

| Method and path | Body | Answer |
|---|---|---|
| `GET /` | — | the page |
| `POST /api/analyze` | the `.blend` (header `X-Filename`) | analysis JSON with `scene_preview` |
| `POST /api/analyze?job=1` | the same | `{"job": id}`, work in a thread |
| `GET /api/analyze/status?id=` | — | `{state, progress, stage, result?}` |
| `POST /api/convert` | the `.blend` plus options as query | `{"job": id}` |
| `GET /api/convert/status?id=` | — | `{state, progress, stage, code, stats, warnings}` |
| `POST /api/preview/state` | `{id, frame, changes, only, rigs, grip, pull, cam}` | `{items, places, bones, keys, set?, grip?, rigs?, cam?}` |
| `GET /api/preview/image?id=&n=` | — | one embedded picture |
| `GET /api/preview/morph?id=&g=&k=` | — | moved points of a shape key |
| `POST /api/edits` | the channel dict | `{"id": ...}` |
| `POST /api/texture` | the bytes (header `X-Filename`) | `{"id": ...}` |
| `GET /tutorial/<name>.webp` | — | a screenshot |

`state` is `running`, `done` or `error`. Progress is 0–100 and only ever goes
up. Jobs live in `_JOBS` (a dict behind a lock); finished ones are pruned to
the last seven, and the number and size of the waiting ones are limited, since
each holds its upload in memory.

A `pull` and a `cam` wish are sanitised before use (`_wish`): a name of at most
200 characters and finite numbers of a sane size, nothing else. This keeps
`inf` and `nan` out of the answer, which the page's `JSON.parse` would refuse.

## The camera view of the viewer

`viewer.toCamera()` puts the view where the camera of the scene is
(`camera` in the scene JSON: name, world matrix, sensor, `free` bits). While
the camera view is on, a drag does not turn the view: it turns the camera.
The page sends the whole turn since the drag started, as an axis and an angle;
the server turns the object and answers with its new place, and the view
follows that place. `free` (from `ScenePreview._free(..., with_turn=True)`)
says which channels may move: a locked or driven channel is dropped on the
server, so the picture shows what the file allows.

## Where to change what

| Want to change | Look at |
|---|---|
| a property is not read from the file | `tools/generate_field_maps.py`, then the exporter section |
| the script contains something wrong | the exporter section, `stats["proof"]` and `warnings` |
| the page looks or behaves differently | `INDEX_HTML` (one string: markup, CSS, one script) |
| a new endpoint | `_SingleHandler._get` / `._post`, then `API` in this file |
| the preview shows something wrongly | `ScenePreview`, `_Motion` |
| a new Blender version | `tools/generate_field_maps.py`, `CHANGELOG.md`, the test matrix |

## Tests

`tests/` has two halves. `test_server_cli.py` needs nothing but pytest: parser,
zstd decoder, the command line, the server, the camera maths and the fact that
every generated script compiles. The other files need `bpy` (they are skipped
without it): they build scenes, convert them, run the generated code in Blender
and compare both scenes.

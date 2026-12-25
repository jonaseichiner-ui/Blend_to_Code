# Blend → Code

[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Blender](https://img.shields.io/badge/Blender-2.80%2B-orange)](https://www.blender.org/)
[![Tests](https://github.com/jonaseichiner-ui/Blend_to_Code/actions/workflows/tests.yml/badge.svg)](https://github.com/jonaseichiner-ui/Blend_to_Code/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)
[![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)](#requirements)

**Convert `.blend` files into executable Blender Python (`bpy`) code** — paste the
result into any AI chat, or run it directly in Blender to rebuild your scene.
No Blender installation is needed on the machine that runs the converter.

![The web page with a model, its sliders and the options](docs/page.png)

Everything lives in a single file, `main.py`, with **zero required
dependencies** (Python 3.10+ standard library only). Just run it:

**Contents:** [Quick start](#quick-start) · [Scopes](#scopes) ·
[Options](#options) · [Features](#features) · [How it works](#how-it-works) ·
[Compatibility](#compatibility--limitations) · [Safety](#safety) ·
[Configuration](#configuration-environment-variables) ·
[Requirements](#requirements) · [Development](#development) ·
[Architecture](docs/ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md)

> **Run the generated code in a new Blender session.** It starts with
> `bpy.ops.wm.read_factory_settings(use_empty=True)`, which closes the open
> file: unsaved work is lost.

## Quick start

### With a double-click

1. Install [Python](https://www.python.org/downloads/) 3.10 or newer, once.
2. On GitHub press **Code**, then **Download ZIP**, and unpack the file.
3. Double-click `main.py`. The page opens in the browser.

Close the black window to stop. If Windows asks how to open the file, choose
**Python** and **Always**. If an editor opens instead: right-click `main.py`,
**Open with**, **Python**.

### Web UI

```bash
python main.py             # starts the server and opens the browser
python main.py 8010        # custom port
python main.py --port 8010 # the same, as an option
python main.py --no-browser
```

The port can also be set with the environment variable `PORT`; a port on the
command line wins. If the port is busy, one of the next 20 is used; if the
program already runs there, only its page is opened.

The page is only for you: other computers cannot reach it, and no file leaves
your computer (see [Safety](#safety)).

Drop a `.blend` on the page: a bar shows how far the reading is (the file is
sent to the program in the background, so the page stays alive), then the model
appears in 3D, with what is in the file next to it. Choose what goes into the script, press **Convert now**, then
**Save .py**, and run the script in Blender's Scripting workspace. Several
files at once give one `.zip`. The button **Tutorial** shows every step.

### CLI

```bash
python main.py scene.blend                                   # Everything scope → stdout
python main.py scene.blend -o out.py                         # write to file
python main.py scene.blend -o out.py --compact               # smallest .py
python main.py scene.blend --reconstruct --no-comments
python main.py scene.blend --target-verts 20000 --weld
python main.py scene.blend -o out.py --readable              # numbers not compressed, 3 times as long
python main.py scene.blend --max-output-mb 0                 # unlimited size
python main.py scene.blend --info                            # JSON analysis only, no code
python main.py --help
python main.py --version
```

`.blend1` backups work too. The exit code is `1` if the conversion failed and
`2` for wrong arguments.

## Scopes

| Scope | What you get |
|---|---|
| **Everything, in full detail** | Every point is kept. The size limit of 25 MB still applies (see [below](#output-size-limiter)); `0` switches it off. |
| **Short enough for an AI chat** (~25k vertices) | Smart proportional reduction that preserves surface coverage and materials; sized for copying into AI chats. |
| **As small as possible** (~6k vertices, `--compact`) | Few points and no comments: the smallest `.py`. |
| **Rebuilt from basic shapes** (`--reconstruct`) | Primitives (cubes, cylinders, UV spheres, …) are detected and re-emitted as Blender primitive calls — by far the shortest code for primitive-based scenes. |

## Options

| Web UI | CLI flag | Effect |
|---|---|---|
| Shapes | *(always on)* | Include object geometry. |
| Reduce evenly | `--no-auto-reduce` to disable | Proportional per-mesh vertex budget instead of cutting meshes off. |
| Largest number of points | `--target-verts N` | Hard vertex budget for the whole file. |
| Merge double points | `--weld` | Merge duplicate/near-duplicate vertices (material- and UV-aware). |
| Animation | `--no-animation` to disable | Actions, f-curves, drivers, shape-key animation. |
| Material nodes | `--no-nodes` to disable | Rebuild material node trees (unknown/legacy node types are skipped with a comment). |
| Texts | `--no-texts` to disable | Blender text datablocks. |
| UV maps | `--no-uvs` to disable | Include UV layers. |
| Textures | `--no-images` to disable | Embed packed images as Base64. Images that are not packed are loaded from their original path. |
| Readable numbers | `--readable` | Numbers are written out instead of compressed (see [below](#compression-without-loss)), for an AI chat or to edit them. About 3 times as long. |
| Comments in the script | `--no-comments` to disable | Write section comments. |
| The script also saves a .blend | `--save-blend` | The generated code also saves the scene as `NAME_rebuilt.blend` when it runs. |
| Limit to 25 MB | `--max-output-mb N` | Largest size of the script, default **25 MB** (`0` = no limit). |

Presets in the UI: **Default**, **Shapes only**, **Minimal (short)**.

### Compression without loss

Points, faces, UVs, weights, shape keys, animation curves and pictures are
always stored as compressed text. Nothing is left out or rounded: a character
model with 3 textures takes 2.3 instead of 7.0 MB, and both scripts build the
same model. The page and `stats["proof"]` say how many numbers and files were
checked:

- Numbers are stored with the same 32 bits as in the `.blend`, sorted so that
  similar bytes are next to each other. Rows that repeat are stored once.
- Right after packing, every part is unpacked again with the code that the
  script itself uses, and compared: all numbers (floats with 32 bits, as in
  Blender), all bytes of files, all pixels of PNG pictures. The compressed
  stream inside a PNG can differ, its content cannot.
- If a part were not the same, the whole script would be stored without
  compression, and a warning would say so.
- Very short scripts stay uncompressed if that is shorter.

### After converting

- **Is everything in it?** The parts of the `.blend` (objects, points,
  textures, bones, drivers, …) are counted and looked up in the script. Red:
  missing. Yellow: left out by an option or the size limit. The check counts
  parts; it does not compare every single setting.
- **What makes the script large?** Shares of pictures, shapes, weights and so on.

### Tutorial

The button **Tutorial** at the top of the page shows the whole way in nine
steps, from packing the textures in Blender to running the script. The steps in
Blender are screenshots of version 5.3, those on the page are drawn, both in
`main.py` (search for `STEPS`). To use another screenshot, add it to
`TUTORIAL_PHOTOS`, give the step `photos` and `size` instead of `draw`, and set
the circles in `marks`.

### Output-size limiter

The converter first writes everything at full quality, compressed without
loss: a mesh with 800,000 points takes 8 MB or more. If the result exceeds the
limit, the meshes are reduced in proportion, and then embedded images,
animation, node trees and texts are left out, in this order. The file is read
only once; reducing large meshes takes a few seconds per mesh. The first
warning and the stats panel say what was reduced or left out. If the code
still does not fit, the warning says so.

## Features

- **Direct `.blend` reading** via the vendored [tinyblend](https://github.com/GabeDube/tinyblend)
  SDNA parser — including modern **zstd-compressed** files (Blender 4.x/5.x)
  with a built-in pure-Python decoder. gzip (and BOM-prefixed files) are handled too. Files back to Blender 2.4x can be read, with the gaps
  listed under [limitations](#compatibility--limitations).
- **Geometry:** meshes with materials, UV layers, smooth shading, sharp edges,
  seams, creases and attributes; curves, font, point clouds, metaballs and lattices as anchors;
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
- **Compositor:** node trees with groups, curves, animation and File Output
  slots, for Blender 4.x and 5.x.
- **Grease Pencil:** both kinds (up to Blender 4.2 and since 4.3) with layers,
  masks, frames, strokes, materials, modifiers and effects.
- **Materials:** node trees rebuilt node by node; packed images embedded.
- **Physics settings:** rigid-body world and bodies, cloth, soft-body and
  particle-system settings are transferred (simulations themselves are not
  baked — they recompute in Blender).
- **Animation:** actions on the modern layered-action API, f-curves with
  per-channel keyframes, drivers, animated shape keys.
- **Parallel extraction:** on larger files the per-object extraction
  runs across all CPU cores in separate processes (results are merged
  in original order, so the output is the same).
  Small files stay serial to avoid process overhead; disable any time
  with `BLEND2CODE_JOBS=0` or `--jobs 0`.
- **Smart decimation:** when a mesh exceeds its vertex budget,
  edge-collapse with topology/material/UV barriers and flip protection
  reduces it while preserving shape and materials (grid clustering
  as fallback for extreme ratios).
- **Interactive 3D preview** in the browser: surfaces with their material
  nodes, image textures and procedural patterns, whole scene or one object,
  orbit/zoom/pan, the camera view (below), and the modes Wireframe, Solid, Material
  Preview and Rendered (with the lights of the scene). Collection instances, curves, NURBS,
  metaballs, texts and the Mirror, Array, Solidify, Screw and Subdivision
  modifiers are rebuilt. Animated objects and armatures can be played back. It
  uses WebGL and falls back to a software renderer. Simplified parts are
  listed below the picture.
- **Move and reset** in the viewer: click an object, light or bone and drag it
  or its arrows, or press G (X, Y, Z for one axis, Esc to cancel). The script
  contains what you moved. Ctrl+Z and Ctrl+Shift+Z undo and redo, and **Save
  picture** saves the view as PNG.
- **Camera view** (**Camera view** button): you look through the camera of the
  scene, and dragging turns that camera itself instead of the view — shift+drag
  and the wheel move it forward, back and sideways. The picture follows the
  camera's real place, so a locked or driven channel simply does not move, and
  one line under the picture says which. What you moved is in the script, as
  the place of the camera.
- **Sliders of the model** in a panel inside the viewer: custom properties,
  shape keys and slider bones, plus every other bone. Drivers, constraints and
  inverse kinematics follow, as in Blender.
- **Missing textures:** image files that are not packed into the `.blend` are
  listed. Add them in the browser, and the preview and the script contain them.

## How it works

1. **Parse** the `.blend` with the SDNA parser (handles raw, gzip and
   zstd-compressed files; Blender 5.x uses native attributes, older
   files use the legacy MFace/MLoop layout).
2. **Extract** an intermediate model: meshes, materials/nodes, objects,
   modifiers, constraints, armatures, actions, physics settings.
3. **Reduce** if needed: clustering decimation with material-preserved
   area-greedy fallback, optional vertex welding, proportional budgets.
4. **Generate** plain `bpy` Python code in the chosen scope. The output is
   code only — running it in Blender rebuilds the scene.

The sections of `main.py`, the HTTP API, the preview and the script staying in
sync, and where to change what: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Compatibility & limitations

- The generated code is tested with Blender 4.2, 4.5, 5.0, 5.2 and 5.3 (see
  [Development](#development)). It also runs in an older version than the one
  that saved the file: one line in the console (`Not in Blender …, skipped`)
  names the settings which that version does not have. `Not set: …` names a
  value that was refused.
- A script from a 4.x file also works in 5.x. Compositor settings that became
  inputs there are converted as Blender does it. A few have no successor and
  are printed: relative sizes of the Blur node, the nodes Sun Beams, Texture
  and Map Value, and the shader node Point Density.
- Not transferred, with a warning: data linked from other files, movie clips,
  masks, Alembic and USD cache files, the strips of the video sequencer, combed
  particle hair, sculpted Multires levels, texture slots of particles, the
  line sets of Freestyle, and the surfaces of Dynamic Paint.
- Not transferred, without a warning: a few rarely used settings, such as the
  layer selection of Data Transfer and the joint bindings of Spline IK, and
  what only concerns the editor: tool and brush settings, keying sets,
  selected edges, and motion path display.
- The script is usually larger than the `.blend`, about twice as large for a
  textured model: a `.blend` can be compressed, while the script is plain
  text, in which embedded images take a third more space.
- Files from before 2.5: animation is not read, and UV maps can be missing
  (seen with a 2.41 file).
- A few very old shader node types no longer exist in modern Blender and
  are skipped (noted in the generated code).
- Physics *settings* are transferred; baked simulation caches are not.
- The browser preview is an approximation: Geometry Nodes, other modifiers,
  particles, sky and environment textures and drivers of materials or modifiers are left out or simplified.
  The generated code contains the real ones. The mode Rendered shows direct
  light with hard shadows, without reflections of other objects.
- The whole source file is held in RAM during conversion; very large
  scenes (100 MB+) want a machine with plenty of memory (16–32 GB
  recommended).

## Safety

- The page listens on `127.0.0.1` only: no other computer can open it. Requests
  that another website makes through your browser are refused.
- Nothing is sent to the internet. There are no cookies, no tracking and no
  fonts or scripts from other servers. The browser remembers the chosen options
  on your computer, nothing else.
- The browser runs only the script of the page itself, so a name inside a
  `.blend` cannot become code. The same is tested for the generated script.
- Files that would unpack to an extreme size are refused. No other programs are
  started to read a file.
- A `.blend` can contain Python code: in text blocks and in drivers. The
  converter never runs it. Text blocks are only stored, and a driver with
  program code is named in a warning. Blender itself does not run such drivers
  while **Preferences > Save & Load > Auto Run Python Scripts** is off, which is
  the default. Leave it off for files from other people.

## Configuration (environment variables)

Safety limits can be tuned without code changes:

| Variable | Default | Effect |
|---|---|---|
| `BLEND2CODE_MAX_INPUT_MB` | `1024` | Maximum accepted upload size (MB) in the web server. |
| `BLEND2CODE_PREVIEW_MAX_FACES` | `1000000` | Largest number of faces in the 3D preview. |
| `BLEND2CODE_MAX_UNPACKED_MB` | `4096` | Maximum size of a compressed file after unpacking. |
| `PORT` | `8000` | Port of the web server. |
| `BLEND2CODE_JOBS` | all cores | Worker processes for parallel object extraction on large files (`0`/`off` = serial; CLI: `--jobs N`). |
| `BLEND2CODE_MP_MIN_BYTES` | `4000000` | Minimum file size for parallel extraction (below that, process overhead would dominate). |
| `BLEND2CODE_MP_CONTEXT` | automatic | How worker processes start: `fork`, `spawn` or `forkserver`. |
| `BLEND2CODE_MAX_WAITING_MB` | `2048` | Most upload data that may wait in the web server at once (the page reports "too many files" beyond it). |
| `BLEND2CODE_DEBUG` | off | `1` prints the traceback of every part of a file that could not be read (the warning is shown either way). |

Example (larger machine, local use only):

```bash
BLEND2CODE_MAX_INPUT_MB=4096 BLEND2CODE_PREVIEW_MAX_FACES=4000000 python main.py
```

## Requirements

- Python 3.10+ — that's it. No packages required.
- Optional, for faster reading of compressed files with Python before 3.14:
  `pip install zstandard`. Without it, a slower built-in decoder is used.

## Development

```bash
pip install pytest
pytest                      # command line, server, decoder, scripts compiling

pip install pyflakes
pyflakes main.py tests/*.py tools/*.py    # what CI checks as well

pip install bpy==5.3.*      # needs the matching Python: 3.13, or 3.11 for 4.2 to 5.0
pytest                      # also builds scenes, converts them and compares
```

On a minimal Linux machine `bpy` also needs the system libraries it is linked
against. Without them `import bpy` fails with "cannot open shared object file".
The sonames it loads are `libXrender.so.1`, `libXi.so.6`, `libxkbcommon.so.0`,
`libSM.so.6`, `libICE.so.6`, `libXfixes.so.3`, `libXxf86vm.so.1` and
`libGL.so.1`; on Debian/Ubuntu these come from the packages `libxrender1`,
`libxi6`, `libxkbcommon0`, `libsm6`, `libice6`, `libxfixes3`, `libxxf86vm1`
and `libgl1`. (Names may differ on other distributions.)

The tests build scenes in Blender, convert the saved file, run the generated
code and compare the settings of both scenes.

The tables between `BEGIN GENERATED FIELD MAPS` and `END GENERATED FIELD MAPS`
in `main.py` say which field of the file holds which property. Do not edit
them by hand; `tools/generate_field_maps.py` finds them by changing one
property at a time in Blender. To add a new Blender version, probe it and the
newest one that is known, each with its own `bpy`, and add the differences:

```bash
python tools/generate_field_maps.py probe 53.json     # with bpy 5.3 (known)
python tools/generate_field_maps.py probe 54.json     # with bpy 5.4 (new)
python tools/generate_field_maps.py add 53.json 54.json     # from old to new
```

`write` makes the tables from scratch, see the top of the tool.

## Credits

- SDNA parser: [tinyblend](https://github.com/GabeDube/tinyblend) by
  Gabriel Dube (MIT), vendored in `main.py` — see the comment at the top
  of the parser section and `LICENSE`.
- Everything else: this project.

## License

[MIT](LICENSE)

# Changelog

All notable changes to this project are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Security

- **A small zstd file can no longer expand past the size limit.** The built-in
  decoder (used when the `zstandard` package is not installed) checked only
  the size a file declares. A crafted file that declared 1 byte could decode to
  gigabytes. Each frame is now held to its declared size, every block to the
  128 KiB the format allows, and the total to `BLEND2CODE_MAX_UNPACKED_MB`.

### Changed

- The packed web page is compressed once and reused, not on every request.
- The cache of unpacked files evicts old entries in one pass instead of
  recounting its size for each entry.
- The nearest-vertex matching of the primitive detection is its own function,
  `_nearest_matching`, so it can be tested alone.
- A part of a file that cannot be read still gives the same warning. With
  `BLEND2CODE_DEBUG=1` its traceback is printed as well.

### Fixed

- A vertex budget smaller than the number of meshes is kept: the largest
  meshes get one vertex each and the rest none, so the total no longer
  overshoots (a budget of 5 across 10 meshes used to give 10).
- A size limit below 1 MB is honoured. The limit was truncated to a whole
  number of megabytes, so `0.005` disabled it.
- The packing jobs of a conversion that fails are cancelled instead of
  running on in the background.
- The fallback from edge-collapse to grid clustering, and the rigid-body
  settings that cannot be read, now show their traceback with
  `BLEND2CODE_DEBUG=1`. A rigid body that cannot be read also gives a warning.
- The documentation lists every `BLEND2CODE_*` variable of the code, and
  says which system libraries `bpy` needs on a minimal Linux machine.

### Added

- `tools/bench.py` times the parser, the conversion and the decimation, for
  comparing two versions on the same machine.
- Tests that need no Blender: a reduced sphere keeps its radius and surface
  within a few percent, random damage to a real file is refused only with a
  readable message, and the rounding matcher is checked on its own.

- **Camera view that moves the camera.** The button *Camera view* now looks
  through the camera of the scene and drags *that camera*: turning, moving it
  sideways and driving it forward or back. The picture follows the real place
  of the camera, so locks and drivers keep working (one line says which), and
  what you moved is written into the script. A quaternion camera and an XYZ or
  XZY camera are all turned exactly; the eye stays where it is during a turn.
- **A bar while the file is read.** The upload shows how far it is, the reading
  of the file goes on in the background and the page shows its stage and how
  far it is, instead of a spinner without words. Conversions already had one.
- **Analysis as a job** (`POST /api/analyze?job=1`) and its status
  (`GET /api/analyze/status?id=`), so that a large file does not block the page.
- Options of the page on the command line: `--no-animation`, `--no-nodes`,
  `--no-texts`, and `--port` for the web interface.
- `docs/ARCHITECTURE.md`: the sections of `main.py`, the data flow, the HTTP
  API, the camera view, where to change what. `CONTRIBUTING.md`, `SECURITY.md`,
  `pyproject.toml` (tool settings only: there is nothing to install).
- A comment line under the picture while the camera view is on.

### Fixed

- A turn of a camera in the preview was applied twice for an object with a
  parent (`(parent·local)⁻¹·D·(parent·local)`) instead of in the room of its
  parent: the picture jumped away from the drag. All three rotation modes are
  now checked with numbers, not by eye.
- A wish from the page (`by`/`turn`) is cleaned before it is used: at most 200
  characters of name, finite numbers, and no larger than a scene can be. Before,
  a huge number could end as `inf` in the answer, which the page cannot parse.
- The zstd decoder and the "the script is Python" cases now have tests; the
  decoder is compared with the reference implementation when it is installed.

### Changed

- The page: sticky header, a version chip, a short list of what the tool does
  without, smoother cards and a tidier tool row above the picture.
- `pytest` runs the page script through `node --check` when node is installed.

## [1.14.1] - 2026-12-24

Found with about 16,000 damaged files and with program code in every text that
is read from a file. No such text became a command in a script.

- Fixed: bone collections that contain each other kept the page busy forever,
  and their script would have frozen Blender. The circle is cut now.
- Fixed: a list in the file that leads back into itself was read up to a
  million times, or without an end. It is read once now.
- Fixed: numbers that are infinite or not a number no longer stop the
  conversion, the script or the page.
- Fixed: a compositor node with a wrong view layer stopped the conversion.
- The server answers damaged requests that ended the connection before.

## [1.14.0] - 2026-12-24

- Scripts are always compressed now, without loss: a character with textures
  takes 2.3 MB instead of 7.0 MB. The option "Smaller file" and `--small`
  are gone. Very short scripts stay as they are if that is shorter.
- Every compressed part is unpacked again right away, with the same code as in
  the script, and compared with the original: every number, every packed file,
  every pixel. The page shows the result. If a part were not the same, the
  script would be stored without compression, with a warning.
- New option "Readable numbers" (`--readable`) for scripts whose numbers should
  be read by a person or an AI chat.
- Compressed numbers are stored with their 32 bits instead of as text, column by
  column, and repeated rows only once; pictures color by color. A mesh with
  800,000 points of random numbers takes 25 instead of 100 seconds, and its
  script is a quarter shorter.
- Several pictures are compressed at the same time.
- Fixed: a mesh with the same name as an armature, curve or lattice lost its
  shape keys in the script. The check of the page did report it.
- Fixed: after opening a second file without reloading the page, the viewer
  could show it with the materials of the first one.
- Fixed: a script with an "Envelope" modifier on an animation curve could, on
  rare occasions, crash Blender because of an error in Blender itself. The
  script goes around it now.
- A double-click on `main.py` starts everything and opens the page. If that
  fails on Windows, the window stays open and shows the reason. A second start
  opens the page that is already running.

Safety:

- Only this computer can reach the page; `--host` is gone. The browser runs
  only the script of the page, and requests from other sites are refused in one
  more way.
- To read a file, no other program or system library is started any more.
- A picture that would unpack to an extreme size is stored as it is, and
  compressed files may unpack to 4 instead of 8 GB. At most 8 files wait for
  the conversion.
- A driver that contains program code is named in a warning.

Removed, because nobody needs it: the system check (`--benchmark`),
`--install-zstandard`, "Check for syntax errors", files packed with xz, and the
server functions behind them.

## [1.13.1] - 2026-12-24

- The tutorial shows close-ups of the real Blender 5.3 for all five steps in
  Blender, with red circles and arrows. Opening the script is now a step of its
  own.

## [1.13.0] - 2026-12-23

Blender 5.2 and 5.3:

- Files from both versions are read and their scripts run there. New are, among
  others, the nodes Raycast, Light Evaluation, Rasterize Points and those for
  lists, inputs of Geometry Nodes modifiers in their new form, attributes with
  one value for the whole mesh, and lights without nodes.
- Scripts no longer print warnings about settings that Blender 6.0 removes.
- A script that runs in an older version names what is missing there in one
  line instead of one line per setting.

The page:

- New look: a clear start, then the viewer at the left and the options at the
  right. Options have simple names, "Convert now" stays in view, the script is
  shown in color, and everything fits on a phone.
- Messages for wrong files say what the file is (ZIP, FBX, picture, ...).
  Warnings of all files are shown when several are converted.
- Textures that Blender makes itself no longer count as missing.

Smaller and faster:

- Above the size limit, the script is stored compressed before anything is left
  out. A mesh with 800,000 points now stays complete; it was cut to 150,000.
- "Smaller file" is about 2.5 times as fast and the result 7 % smaller for a
  character with textures.
- Compressed files are read twice as fast without the package `zstandard`.

Fixed:

- A damaged file could make the program run on without an end and fill the
  memory.
- An empty mesh was marked as cut off.

## [1.12.0] - 2026-12-23

- Tutorial: a button at the top opens eight steps with pictures, from packing
  the textures in Blender to running the script. Red circles and arrows show
  where to click.
- "Is everything in it?" after converting: the parts of the `.blend` are
  counted and looked up in the script. What is missing is red.
- The page shows what makes the script large.
- Option "Smaller file" (`--small`): the same content as compressed text. The
  scope "Compact" uses it too, so its pictures and weights are smaller.
- 3D viewer: undo and redo (Ctrl+Z, Ctrl+Shift+Z), and "Save picture" for the
  current view as PNG.
- Color attributes and weights of Grease Pencil points are no longer rounded.
- Everything is in English now. Removed: the German names of command line
  options (`--compact`, `--reconstruct`, `--no-uvs`, … are the names) and of
  the scopes in the API (`everything`, `chat`, `compact`, `reconstruct`).

## [1.11.0] - 2026-12-23

More of the `.blend` is in the script. Found by comparing every readable
setting of a real rig before and after:

- Drivers: "Use Self" was read wrongly, so expressions with `self` stopped
  working. Muted drivers stay muted, and fallback values, context properties
  and the shape of driver curves are kept.
- Actions: blending, influence, extrapolation and "NLA off" when an action
  is mixed with NLA tracks.
- Rigs: the settings of the iTaSC solver, mirrored posing, locked vertex
  groups. Objects on a bone are attached after the bones are built.
- Nodes: muted links stay muted, in the 3D viewer as well. Collapsed nodes,
  their width, own colors and hidden options.
- Lights: light and shadow linking with excluded members, and the visibility
  of lights for the camera and as shadow catchers.
- Scenes: ray tracing of EEVEE, the shutter curve of motion blur, stereo
  views, muted sound, shading of Workbench renders.
- Meshes: hidden points, edges and faces. Images: "View as Render" and half
  precision. Line Art settings of objects and materials.
- A note says that line sets of Freestyle are not exported.

## [1.10.0] - 2026-12-23

The 3D viewer is now an editor:

- Move: click an object, light, camera, empty or bone and drag it or its
  arrows, or press G (then X, Y or Z for one axis, Esc to cancel). Bones that
  hang on another one are turned instead. Locks and limits are respected, and
  inverse kinematics, constraints and children follow.
- Reset puts back what is selected, or everything.
- The generated script contains what was moved and set in the viewer.
  Animations of moved things are shifted as a whole.
- The sliders are in a panel inside the viewer, like in Blender (N hides it).
- Four display modes as in Blender: Wireframe, Solid, Material Preview and
  Rendered. Rendered uses the lights with shadows, the color of the world and
  the view transform of the scene.
- Lights, cameras, empties and bones are drawn, bones with their own shapes
  and colors.

## [1.9.0] - 2026-12-23

3D viewer:

- Textures: the viewer now follows the material nodes, also through node
  groups, mix nodes, color ramps, mappings, several UV maps and box, sphere
  and tube projection. Procedural patterns are drawn as well.
- Texture files that are not inside the `.blend` are listed, and can be added
  as files or as a folder. The generated script then contains them too. TGA,
  DDS, PSD and TIFF work although browsers do not know them.
- Sliders of the model: custom properties, shape keys and slider bones of a
  rig can be moved in the viewer, and every bone can be moved by hand.
  Drivers, constraints and inverse kinematics (with pole, limits, locks,
  stiffness and stretching) react as in Blender, also during an animation.
- Files and folders can be dropped anywhere on the page.
- Subdivision gives the exact surface of Blender.

Fixed in the web page:

- After a model with textures, no other one could be shown.
- Choosing the same file again did nothing, and a slow analysis could replace
  the one of a file chosen later.

Fixed in the generated code:

- Constraints between bones lost their target space (pose, local with parent,
  local with owner orientation), because it was set before the target.
- Limits, step, description and default of custom properties are kept, so that
  the sliders have the same range.
- Script texts keep "Register". A warning says that such a script, for example
  the control panel of a rig, does not run by itself.

## [1.8.0] - 2026-12-23

3D viewer:

- New viewer: it draws real, shaded surfaces with material colors, image
  textures, transparency and texts. The old one left out most faces, so that
  often only dots were visible. Without WebGL it draws in software.
- It shows the visible objects of the scene as Blender does: collection
  instances, hidden objects, curves, NURBS surfaces, metaballs, armatures,
  shape keys, Mirror, Array, Solidify, Screw and Subdivision modifiers.
- Camera view, start view that fits the scene, and playback that includes
  bones. What the preview simplifies is listed below it.
- Meshes with millions of faces are simplified without holes.

Now converted:

- Compositor nodes with their groups, animation and output files, also from
  4.x files to the node groups of Blender 5.0.
- Item lists of repeat, simulation, for-each, bake, capture, menu switch and
  index switch nodes; zones, panels and menus of node groups.
- NURBS surfaces, F-Curve modifiers, NLA, action slots, light probes, force
  fields, fluid settings, curve maps and custom bevel profiles, legacy
  textures, hair curves, fonts, sounds, bone targets of Armature constraints,
  own texture spaces, view layers, data-blocks and actions without users.
- Grease Pencil with layers, groups, masks, keyframes, point attributes,
  modifiers (including the segments of Dash and Time and the colors of Tint)
  and effects. Drawings of files up to 4.2 also work in newer versions.
- Attributes of all kinds on meshes, curves and point clouds, and texture
  nodes.

Fixed:

- Small meshes could lose their faces when a large scene was reduced to fit
  the size limit, for example the floor below a detailed figure.
- `--reconstruct` put UVs, materials and other data on the wrong faces of
  recognized primitives. An operator is now used only if it creates exactly
  the same mesh including its UVs.
- The render formats JPEG 2000, DPX, Cineon and raw Targa, and color depths
  of 10 and 12 bit, became another format or depth.
- Scripts from files of 4.x lost the content of repeat zones in Blender 5.0,
  because sockets were found by their position only.
- Scripts from 4.x files in Blender 4.5 and 5.0: compositor settings that are
  inputs there (axis of Flip, area of Crop, size of Glare and many more) were
  written as numbers or lost, and nodes with a new name were left out. The
  result now matches what Blender makes of the file itself.
- Color Balance of 4.2 files got wrong colors, because its two sets of values
  overwrite each other. Channel Matte kept its channels only for RGB.
- The sampling pattern of Cycles was lost.
- Files of 4.x were reported as version 4.0.5 instead of 4.5, so that settings
  of the wrong version could be used.
- Data-blocks could be mixed up in files that use a memory address twice.
- Reading zstd data and large meshes is faster and needs less memory.
- `--benchmark` reported no vertices for the preview.

## [1.7.0] - 2026-12-22

Changed behavior:

- The web server listens on `127.0.0.1` only. Use `--host 0.0.0.0` for access
  from other computers. Requests with a foreign `Host` or `Origin` are refused.
- `zstandard` is no longer installed automatically; use `--install-zstandard`.
  `BLEND2CODE_NO_AUTOINSTALL` has no effect any more.
- `--save-blend` writes `NAME_rebuilt.blend`, never over the source file.
- Unknown options and wrong values are errors (exit code 2). Options have
  English names; the German ones still work.
- Warnings, messages and comments in the generated code are in English.

Fixed, generated code:

- NURBS curves stopped the script with an error.
- Embedded texts could break the script and lost lines starting with `#`.
- Names of objects and files could insert code into the script.
- Lost or wrong without a warning: smooth shading, edge data, modifier and
  constraint settings, light power, size and spot angle, camera shift and depth
  of field, empties, collection instances, text alignment, color ramps, node
  settings, links between sockets with the same name, driver types, parenting
  to bones and vertices, view layers, render and unit settings.
- Images that are not packed keep their path and are loaded from it.
- Data that is not converted (linked files, sounds, fonts, compositor ...) is
  named in the warnings.
- Settings are now read from tables made by `tools/generate_field_maps.py`
  instead of guessed field names.
- Files from Blender 2.4x to 2.7x: UV maps, faces, bone roll and renamed inputs
  of the Principled BSDF.

Fixed, converter:

- The analysis (`--info`, web UI) counts packed images of current files and says
  how many parts it could not read.
- No temporary copies of the file are left behind; it is read in memory.
- Damaged or incomplete zstd data gives an error instead of hanging.
- The size limiter reads the file once, continues from the last result and
  keeps more vertices. Reduced meshes have no duplicate faces any more.
- Server: rejected uploads get a readable error, the upload limit covers all
  requests, job IDs cannot be guessed.
- Command line: `.blend1` files, output with any characters on Windows, clear
  messages for unreadable files, no overwriting of the input file.

Added: tests with Blender 4.2, 4.5 and 5.0 and a GitHub workflow that runs them.

## [1.6.0] - 2026-12-22

- Multiprocessing: object extraction now runs in parallel worker
  processes using all CPU cores (files >= 4 MB by default, at least
  4 objects). Results are merged in original object order and are
  byte-identical to serial extraction (verified for fork and spawn —
  the Windows path). Any parallel failure falls back to serial
  extraction automatically. Controlled via `BLEND2CODE_JOBS`
  (0/off = serial), `--jobs N` (CLI), the `jobs` convert option, and
  `BLEND2CODE_MP_MIN_BYTES` / `BLEND2CODE_MP_CONTEXT` for tuning.

## [1.5.1] - 2026-12-22

- Repository cleanup: removed the `tests/` folder (including the former
  embedded demo used as a smoke-test fixture). The benchmark now simply
  skips its demo timings unless a `demo.blend` sits next to `main.py`.
  CI is reduced to a compile + `--version` check on Python 3.10-3.12.

## [1.5.0] - 2026-12-22

- Automatic setup on server start: if the optional fast zstd package
  (`zstandard`) is missing, it is installed via pip automatically
  (one-time, ~1 MB) before the server starts; the browser opens as
  before. Disable with `BLEND2CODE_NO_AUTOINSTALL=1`. Failures are
  non-fatal — the built-in pure-Python decoder is used instead.
- The embedded demo .blend and its "Load demo file" button are removed,
  as are the "Run system check" / report-download buttons in the web UI.
  `main.py` is ~170 KB smaller. The system check remains available via
  CLI (`python main.py --benchmark`) and the `/api/benchmark` endpoint;
  the demo timings use a `demo.blend` found next to `main.py` or in
  `tests/` (the former embedded demo now ships as the smoke-test
  fixture `tests/demo.blend`).

## [1.4.0] - 2026-12-22

- Animated preview playback: when the whole-scene preview contains
  animated objects, a play button and frame slider appear below the
  canvas. Object location/rotation/scale animation (including parent
  chains) is sampled from the actions (bezier-evaluated, up to ~180
  samples) on the server and played back in the browser; static objects
  stay in place. Shape-key and driver animation is not shown in the
  preview (the generated code contains the full animation).
- The whole-scene preview is now also available right after file
  selection (previously only after converting).

## [1.3.0] - 2026-12-22

- Edge-collapse decimation replaces grid clustering as the primary
  vertex-reduction path (used in Everything-with-caps and Compact):
  shortest-edge collapses to the midpoint with link-condition topology
  checks, material/sharp-edge/UV-seam barriers and normal-flip rollback.
  Results are guaranteed free of degenerate faces and preserve the
  silhouette (e.g. a 3010-vertex sphere reduced to 700 keeps its radius
  within 0.25%). Grid clustering remains as fallback for extreme
  reduction ratios (>12:1) and very large meshes, finishing partial
  edge-collapse results within a 12 s per-mesh budget.

## [1.2.0] - 2026-12-22

- Geometry Nodes support: node trees (Blender 5.x `bNodeTree` and legacy
  `NodeTree`) are rebuilt as `GeometryNodeTree` groups with their
  interface sockets, node input defaults, material references and nested
  group instances, and assigned to `NODES` modifiers.
- Grease Pencil support (GP v3 on Blender ≥ 5.0 and legacy v2): layers,
  frames, stroke points and materials are exported and recreated via
  `bpy.data.grease_pencils`.
- Array modifier offsets are now emitted (relative, constant and
  object-based offsets, fit modes, start/end caps and curve target);
  previously only `count` was transferred.

## [1.1.0] - 2026-12-22

- System check / benchmark: "Run system check" button in the web UI,
  `/api/benchmark` endpoint and `python main.py --benchmark [report.txt]`
  CLI — hardware info (CPU/RAM/GPU detection; the GPU is reported, not
  used) plus converter timings, downloadable as a text report.
- `--info` CLI mode: JSON analysis of a `.blend` without code generation.
- Configurable safety limits via `BLEND2CODE_MAX_INPUT_MB` and
  `BLEND2CODE_ANALYZE_MAX_VERTS` environment variables.
- Preview now also applies local Array and Subdivision modifiers
  (previously only Mirror).
- CI smoke test (`.github/workflows/ci.yml` + `tests/smoke_test.py`).

## [1.0.0] - 2026-12-22

Initial public release.

- Single-file converter: `.blend` → executable Blender Python (`bpy`) code.
- Web UI with file detection, options, interactive 3D preview
  (whole scene or per mesh, orbit/zoom/pan, shaded + wireframe) and a
  built-in demo file.
- CLI with scopes Everything / Chat-friendly / Compact / Reconstructive.
- Vendored tinyblend SDNA parser for reading `.blend` files directly,
  including zstd-compressed files (Blender 4.x/5.x) with a built-in
  pure-Python zstd decoder; gzip and xz/LZMA variants supported too.
- Geometry export with smart auto-reduction, vertex welding,
  material-preserved decimation and an output-size limiter
  (default 25 MB, staged fallbacks: images → animation → nodes → texts).
- Materials and node trees, UVs, color attributes, packed images
  (Base64), curves/font/point-cloud/metaball anchors, armatures,
  shape keys, vertex groups (including shared meshes with differing
  per-object groups), modifiers, constraints, collections,
  rigid-body/cloth/soft-body/particle settings, actions and drivers.
- Legacy file support (e.g. Blender 2.79) via DNA field fallbacks.
- Preview geometry generated by voxel clustering with dual faces;
  local Mirror modifiers are applied in the preview.

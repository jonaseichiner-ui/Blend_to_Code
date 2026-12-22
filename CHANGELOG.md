# Changelog

All notable changes to this project are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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

# Contributing

Thanks for having a look. This is a small project with a few strict rules; the
rest is open. There is no CLA and no form to fill in: an issue or a pull
request is enough.

## Rules that are not negotiable

1. **No dependencies.** `main.py` must run on a bare Python 3.10 with nothing
   installed. Optional packages are only allowed inside a `try`, so that the
   program works without them.
2. **One file.** The program is `main.py`. If a change needs a new module, the
   change is probably too big.
3. **The generated block stays generated.** Between
   `# BEGIN GENERATED FIELD MAPS` and `# END GENERATED FIELD MAPS` nothing is
   edited by hand; `tools/generate_field_maps.py` writes it.
4. **Nothing that reads a file may run code.** Strings from a `.blend` (driver
   expressions, text blocks, names) never reach `eval`, `exec`, `compile`, a
   shell or a path that is used as a command. `tests/test_server_cli.py` checks
   the driver expressions.
5. **The page must keep working without extras.** It is one HTML string in
   `main.py`: no CDN, no external font, no build step. `node --check` runs on it
   in the tests when node is installed.

## Style

- Python 3.10, standard library. Lines up to 79 characters; comments say *why*,
  not *what*.
- Names that say what a thing is, in plain words: `found`, `wanted`, `places`.
- Errors that the user can read: no traceback on the console for a damaged
  file, a message that says what was wrong.
- The page has no framework: plain DOM, one script at the end of the body.

## Setting up

```bash
git clone https://github.com/jonaseichiner-ui/Blend_to_Code
cd Blend_to_Code
pip install pytest
python -m pytest tests -q          # ~20 s, no Blender needed
```

To also test against a real Blender:

```bash
pip install "bpy==4.2.*"           # needs Python 3.11; 5.2/5.3 need 3.13
python -m pytest tests -q
```

Lint (also what CI runs):

```bash
pip install pyflakes
python -m pyflakes main.py tests/*.py tools/*.py
python -m compileall -q main.py
```

## What to test

A change should come with a test that fails without it. The bpy-free tests are
the fastest and run everywhere:

- `tests/test_server_cli.py` — parser, zstd decoder, command line, server,
  camera maths, "every script compiles".
- `tests/test_converter.py`, `test_features.py`, `test_preview.py`,
  `test_roundtrip.py`, `test_settings.py`, `test_versions.py` — need `bpy`;
  they build a scene, convert it, run the script and compare both scenes.

Fixtures live in `tests/files/`: `rig.blend` (bones, a slider bone, shape keys,
a texture) and `old_file.blend` (an older format). They are built by
`tests/files/make_rig.py` and `make_old_file.py` and must stay small.

## Adding support for a new Blender version

The field maps are found by probing a real Blender, one property at a time:

```bash
python tools/generate_field_maps.py probe 53.json     # with bpy 5.3 (known)
python tools/generate_field_maps.py probe 54.json     # with bpy 5.4 (new)
python tools/generate_field_maps.py add 53.json 54.json
```

Then add the version to the matrix in `.github/workflows/tests.yml`, to
`CHANGELOG.md` and, if the layout changed, to `tests/test_versions.py`.

## Pull requests

- One topic per pull request, with a sentence about the *why* in the
  description.
- `CHANGELOG.md` gets a line under `## [Unreleased]` (Fixed / Added / Changed).
- Keep the diff small and readable: no reformatting of code you did not change.
- CI must be green: the bpy-free job on Linux and Windows, and the Blender
  matrix (4.2, 4.5, 5.0, 5.2, 5.3).

## Reporting a bug

Please include:

- the Blender version that saved the file, and the version that should run the
  script,
- what you expected and what happened (a warning from the page, a traceback
  from Blender, a wrong part of the model),
- if you can share it, the `.blend` (or a small file that still shows the
  problem). If you cannot, the analysis JSON of `python main.py file.blend
  --info` usually helps a lot.

Security problems: see [SECURITY.md](SECURITY.md).

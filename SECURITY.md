# Security

Blend → Code reads untrusted files: a `.blend` can come from anywhere. This
page says what that means, what the program does about it, and how to report a
problem.

## Reporting

Please use GitHub's **private vulnerability reporting** (repository → Security
→ *Report a vulnerability*) instead of a public issue. A short message with the
file that shows the problem (or the steps to make one) is enough. There is no
bug bounty; you will get an answer and a fix, and credit if you want it.

## What the program protects against

**A file must not become code.**

- Driver expressions are read with a small parser (`_Formula`), which
  understands numbers, `+ - * / % **`, comparisons, `and or not`, `if/else`
  and the properties of the file. It never calls `eval`/`exec`/`compile`.
  Anything it does not understand becomes a number or is dropped, and the
  script contains a constant instead.
- Names, texts, rna paths and comments from the file are escaped before they
  are written into the script (`py_repr`, `_quoted`, `one_line`), so a name
  cannot end the string it is in.
- Text blocks of the file are written as *data* (`bpy.data.texts.new(...)` with
  a string), never executed.
- `apply_edits` and the preview only accept channels of objects that the file
  has, with paths from a fixed list.

**A damaged file must not take the program down.**

- Sizes, counts and indices from the file are checked before they are used
  (`_check_unpacked`, the block reader, the geometry paths). A wrong block size,
  a list that leads back into itself, a bone collection that contains itself
  and numbers that are `inf`/`nan` all end as a message, not as a crash.
- The zstd decoder of this program (`_pzstd_decompress`) is its own; it is
  compared against the reference implementation in the tests. It refuses
  frames it cannot read instead of running away.
- Decompressed data is cached only up to a budget; the cache is dropped after
  a conversion.

**The web page is only for this computer.**

- The server listens on `127.0.0.1` (not on the network). Requests whose `Host`
  is not this computer are refused, as are `POST`s from another origin
  (`Origin`/`Sec-Fetch-Site`), and only the page's own script may run (no
  inline handlers, a strict content policy).
- No file ever leaves the computer. There is no telemetry, no update check, no
  external resource on the page (no font, no script, no picture from the
  internet).
- Uploads are limited in size; the number and the total size of the files that
  wait to be converted are limited too; job ids are random and unguessable.
- What is moved in the viewer is stored under an id, and a conversion refers to
  that id; nothing else is kept.

## What is *not* protected

- **The generated script is a program.** Run it in Blender with the same care
  as any script: it calls `bpy.ops.wm.read_factory_settings`, which closes the
  open file without saving it.
- **Paths from the file.** Images that are not packed are loaded from the path
  that the `.blend` names, as Blender would. That path is read, not executed.
- **A hostile page in your browser.** The server refuses other origins, but
  keep the program running only while you use it, as with any local tool.
- **Denial of service on yourself.** A very large or very strange file can
  still take a long time or a lot of memory; the limits (`BLEND2CODE_*`
  environment variables, see the README) exist for that.

## Supported versions

The latest release. Fixes go out as a new patch version; older versions are not
maintained separately.

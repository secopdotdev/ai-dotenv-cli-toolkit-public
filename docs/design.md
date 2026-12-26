# Design note: `replace` and its verifier

`replace` edits live secrets in bulk. A bug in it could change a value nobody asked to change, and a
dry run, which prints only key names, would not show that.

The command therefore has two implementations of the same rule:

- `src/env_toolkit/replace.py` parses the file into lines and parts, and builds the new content.
- `src/env_toolkit/verifier.py` is a second, simple, line-by-line reference. From the **original**
  bytes it works out what each line must be, and compares that with the result. It also splits each
  result line again and requires the same quote, value and comment boundaries.

The verifier shares no code with the transformer: no parser, no matcher, no helper. Keep it that way.
Shared code would share its bugs, and the check would agree with a wrong result.

It runs twice: on the in-memory result before anything is written (a failure means exit 1, no backup,
no change), and on the file read back after the write (a failure means exit 3; the backup path is
printed and nothing is restored automatically).

What it cannot catch: a mistake in the rule itself that both implementations were written to follow.

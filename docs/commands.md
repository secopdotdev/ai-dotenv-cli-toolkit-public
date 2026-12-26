# Command reference

What each command is for, what it prints and the exit codes are in the [README](../README.md); so are
the [Known limits](../README.md#known-limits), which apply to everything here, and the
[ordinary files that are refused](../README.md#ordinary-files-that-are-refused).

## migrate

```
env-toolkit migrate [--dir DIR] [--template FILE] [--env FILE] [--backup FILE]
                    [--renames "OLD=NEW,..."] [--renames-file FILE.json]
                    [--apply] [--force]
```

| Option | Meaning | Default |
|---|---|---|
| `--dir` | Folder that holds the env file and the template | `.` |
| `--template` | Template file name | first match in the list in the README |
| `--env` | Env file name | `.env` |
| `--backup` | Backup file name | `migrate.env` |
| `--renames` | Old key names to new ones, applied before values are carried over | none |
| `--renames-file` | The same from a JSON object; `--renames` wins when both name a key | none |
| `--apply` | Write the files | off |
| `--force` | Overwrite an existing backup | off |

Behaviour:

- A missing env file is fine: the new one is built from the template and there is no backup.
- The output lists, by key name: values kept as blank or `none`, renamed keys, old keys whose value
  was not carried because the new key already had one, keys carried over as extras, and keys that
  still need a value.
- The template's comment for a key that needs a value is shown as a hint only when `example`,
  `template`, `sample`, `dist` or `defaults` is a whole part of the template's file name, split on
  `.`, `-` and `_`, and it is not the env file or the backup.
- A backup that names the env file or the template is refused.
- An existing backup is refused unless `--force`. After a first `--apply`, a forced second run backs
  up the already migrated file, so the original is gone.
- A line that is not blank, a comment or `KEY=value` can stop the run; it is named by number. So can a
  line that may be a piece of the value above it, for example a blank `url=` the template does not
  have, or a value left open. Do not count on this to catch a badly written value
  ([the rule](../README.md#one-rule-for-values)).
- A file that is not UTF-8 is refused.

## diff

```
env-toolkit diff FILE_A FILE_B
```

Prints the number of keys in each file and the key names only one of them has. Values are not
compared. A listed key name can be part of a secret, for example in the cases under Known limits 1
and 2 (the [README](../README.md#what-each-command-prints) lists more).

## reorg

```
env-toolkit reorg --target FILE [--structure FILE] [--fix-inline] [--apply] [--force]
```

At least one of `--fix-inline` and `--structure` is needed.

- `--fix-inline` moves `KEY=value  # note` to a `# note` line above `KEY=value`. A `#` inside a
  properly closed quoted value under a `NAME=` key, or with no space before it after an unquoted
  value, is part of the value and stays. A non-breaking space and some other Unicode characters count
  as a space here (Known limits 3 in the [README](../README.md#known-limits)).
- `--structure` orders the target like the structure file and takes the comments from that file.
  Comments of the target that are not in the result are reported by line number.
- `--apply` writes `<target>.bak` first. An existing `.bak` is refused unless `--force`.
- It stops, naming line numbers, on a line that may be a piece of the value above it, on a value
  left open, and on an unclosed quote or triple quote. With `--structure` it can also stop on other input it cannot read.
  A badly written value can still get through (Known limit 1).
- A file that is not UTF-8 is refused.
- A byte order mark and the line-end style are kept.

## report

```
env-toolkit report FILE [--duplicates-only] [--json]
```

The plain output has the line and key counts, duplicate keys with their line numbers, the numbers of
lines with inline comments, and a count of value shapes. `--json` adds one entry per key or unreadable
line with its line number, key name and shape. A key name can be part of a secret, for example in the
cases under Known limits 1 and 2 (the [README](../README.md#what-each-command-prints) lists more).

## replace

```
env-toolkit replace --env FILE --from OLD --to NEW [--keys K1,K2] [--include-comments]
                    [--word-boundary | --no-word-boundary] [--backup PATH] [--force] [--apply]
```

- Only values change. `--include-comments` also changes full-line comments, and the inline comments
  of the selected keys.
- With the default `--word-boundary`, `OLD` matches only when the character before it is not a
  letter, digit, `_` or `-`, and the character after it is not a letter, digit or `-`. A match
  followed by `.` and a letter or digit is left unchanged and counted as ambiguous; a trailing dot is
  fine. `--no-word-boundary` is a plain substring replacement.
- Quotes, inline comments, per-line CRLF or LF and a byte order mark are kept.
- Without `--apply` it lists the keys in scope and no counts. It does not show what would match.
- `--apply` is not a preview: what it prints and whether it writes show whether `OLD` matched. It
  checks that the backup and the file can be written, checks the result in memory, writes the backup
  (default `<env>.pre-replace.bak`), writes the file, reads it back and checks it again, then prints
  the counts. The mode becomes `0600`; owner and group are kept when the system allows it, and a
  warning says so when it does not.
- It refuses when: `--from` or `--to` is empty or not UTF-8, they are equal, or either holds a quote,
  a backslash, a line break, `$`, or whitespace followed by `#`, starts with `#`, or starts or ends
  with whitespace; the file is missing, a symlink, not UTF-8, or has duplicate keys or a properly
  quoted value over several lines; `--keys` names a key the file does not have; with `--apply`, the
  backup exists and `--force` is not given, or the backup or the file cannot be written. It also stops
  on lines it cannot parse, that may be a piece of the value above them, or that leave a value
  open. A value that breaks
  [the rule](../README.md#one-rule-for-values) may still be edited in part, and parts of it printed.

## push

```
env-toolkit push --keys K1,K2 --local-env FILE --ssh-host HOST --remote-env PATH [--apply] [--force]
```

- Runs `ssh HOST python3 -` and sends a small script, with the chosen lines, on standard input.
- A `HOST` that is empty or starts with `-` is refused, exit 1, before `ssh` is run.
- Every requested key must be in the local file, or nothing is pushed. If a key occurs twice there,
  the last one is used.
- A local value that may not be whole is refused before anything is sent; a remote one stops the
  script with the remote file unchanged. This does not catch every value that breaks
  [the rule](../README.md#one-rule-for-values): such a value can be sent cut, with exit 0, or left in
  pieces on the remote (Known limits 1 and 2 in the [README](../README.md#known-limits)).
- Before it replaces the remote file it writes the old one to `<remote file>.pre-push.bak`, mode
  `0600`, and adds that name to `.gitignore` in the same folder. An existing backup is refused unless
  `--force`, which overwrites it. When nothing would change, nothing is written.
- Other remote lines, their line ends and a byte order mark are left as they were. A symlinked remote
  file is followed; the backup goes beside the real file.
- A missing remote file makes the run fail with the remote Python error.
- With `--apply`, exit 0 needs a `MERGED:` or `UNCHANGED:` line from the remote. A host that exits 0
  without running the script gives exit 1. Remote output that is not UTF-8 is shown with
  replacement characters.

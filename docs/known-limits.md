# Known limits 1 and 2 in detail

The short statements, and limits 3 to 7, are in the [README](../README.md#known-limits). All
examples use made-up values. Run them in an empty folder, with `env-toolkit` installed.

[One rule for values](../README.md#one-rule-for-values) covers everything on this page. The tables
below show what was seen, in the shapes tried. They are **examples, not a complete list**. A dash, or
a command that is not named, means nothing was seen in that shape; it never means that the command is
safe with it.

## 1. An unquoted value split over two lines

**This can cut a value short with exit 0, and can print part of the secret as a key name.**

It happens when a value without quotes is split over two or more lines and a later line can be read
as a line of its own, for example as `name=text` or a comment.

```sh
demo=$(mktemp -d) && cd "$demo" && mkdir bin
printf '#!/bin/sh\nshift\nexec "$@"\n' > bin/ssh && chmod 755 bin/ssh  # stand-in for ssh: runs here
printf 'K=FAKEfirstLineABCdef0123456789abcd\nfaketail=Xy12\n' > local.env
printf 'K=fake-old\n' > remote.env

PATH="$demo/bin:$PATH" env-toolkit push --keys K --local-env local.env \
    --ssh-host host.example --remote-env "$demo/remote.env" --apply     # exit 0, "MERGED:K"
cat remote.env                          # only the first line of K was sent
env-toolkit diff local.env remote.env   # lists faketail as a key name
cat remote.env.pre-push.bak             # the remote file as it was
```

The writing commands refuse a first line that says it goes on (a trailing backslash, a bracket or
quote left open) and a second line, other than a comment, indented further than the first, in the
forms listed under [ordinary files that are refused](../README.md#ordinary-files-that-are-refused).

Some forms that a reader can see are open are not among them. Two examples, both cut when the second line reads as
a line of its own:

| First and second line | `push` | `migrate`, `reorg --structure` | `reorg --fix-inline` |
|---|---|---|---|
| `K=pre"FAKEfirst` and `tail=x # y"`: a quote opened inside the value that closes after a ` #` | **CUT** | **CUT**: the second line is moved away | moves `# y"` out of the value |
| `K=a{"b":"c",` and `tail=x}`: a bracket opened inside the value | **CUT** | **CUT**: the second line is moved away | no change |

`diff` and the `replace` preview list `tail` as a key. `migrate` also drops the ` # y"` part.
Also seen to cut: `$(` or `${` opened inside quotes within the value (`K=a"$(echo FAKEfirst"`, then `tail=x")"`), and a quote opened inside the value that closes after a backslash, beside the other quote mark, or in a line starting with `#`. These are examples, not a complete list.

The tables below are for values with none of the signs listed as refused, at the same indent.

A value split over **exactly two adjacent lines**. **CUT** means exit 0 and `K` is shorter
afterwards. **stops** means the command exited 1 and wrote nothing. `tail` stands for letters, digits
or `_`, starting with a letter or `_`; `TAIL` is the same in upper case only.

| Second line | `push` | `migrate --apply` | `reorg --structure --apply` | Seen to print the second line |
|---|---|---|---|---|
| `name=text`, where the name is all upper-case, all lower-case or holds `_`; `TAIL==text` | **CUT**: sends the first line only | **CUT** | **CUT** | `diff`, `report --json`, `replace`, `migrate`, `reorg` |
| `TAIL=` with a `_` in the name, nothing after `=` | **CUT** | **CUT** | **CUT** | `diff`, `report --json`, `replace`, `migrate`, `reorg` |
| `TAIL=` with no `_`, nothing after `=` | stops | **CUT** | **CUT** | `diff`, `report --json`, `replace`, `migrate`, `reorg` |
| `TAIL==` | stops | **CUT**, unless the first line holds only base64 characters | stops, or no change | `diff`, `report --json`, `replace`, `migrate` |
| `name=`, `name==` or `name==text` with a name that is not all upper-case; `Name=text` in mixed case with no `_` | stops | stops | stops | `diff`, `report --json` |
| A comment: `#` and then a space, `#`, `-` or `=`; or `#NAME=text` in upper case | **CUT** | **CUT**: the line is removed | **CUT**: the line is removed | - (`migrate` and `reorg` report its line number) |
| Any other line starting with `#` (`#text`, `#name=text`) | stops | **CUT**: the line is removed | **CUT**: the line is removed | - (as above) |
| `[tail]`, `export tail`, `set -tail`, `tail =`, `a.tail=`, `9tail=text` | **CUT** | stops | stops | `replace` (the `a.tail=` form) |

`replace` stopped on the other second lines that it did not print, except comments, which it leaves
where they are. A last line of mixed-case base64 ending in `=` is a `Name=` line, the fifth row.
`report` without `--json` also prints a second line that occurs twice.

With more than two lines, again examples:

| Between the first and last line | What was seen |
|---|---|
| A blank line, or a `# note` line | as in the table above, and `migrate` and `reorg --structure` also cut before `TAIL==` under a base64 first line |
| A line that reads as `NAME=` in upper case with no `_` | `push` stopped. `migrate` and `reorg --structure` cut before the shapes they cut in the table above |
| A line such as `DB_NAME=`, `name=text` or `NAME=text` | **`push` sent the first line only in every shape tried.** `migrate` and `reorg --structure` cut as in the table above |
| A line that reads as `name=` in lower case, or one that is not `KEY=value` at all | `push`, `migrate`, `reorg --structure` and `replace` stopped |

`diff` and `report --json` can print a later line in all four cases, and `diff`, `replace`, `migrate`
and `reorg` can print the name on a middle line.

Does a copy of the whole value survive a cut?

- `push`, wrapped value in the local file: the local file still has it. The remote's old file is in
  `<remote-env>.pre-push.bak` until a later `push` with `--force` overwrites it.
- `push` over a remote file that holds a wrapped value: if the second line reads as a line of its own
  (`faketail=text`, a comment), the new `K` line is written and the old second line stays, exit 0.
- `migrate --apply`: the original file is in `migrate.env`. `reorg --apply`: it is in
  `<target>.bak`. A later run with `--force` overwrites that backup with the already cut file, and
  then no copy is left.

### Badly quoted values and unusual names

| Written as | Seen to cut | Seen to print | `reorg --fix-inline` alone, with ` #` on a later line |
|---|---|---|---|
| Closing quote followed by more text on the first line (`K="a"b`) | `push`, `migrate`, `reorg --structure` | `diff`, `report --json`, `replace`, `migrate`, `reorg` | can change the value |
| Closing quote at the end of the first line, and more of the value below it | `push` sends the quoted part only; `migrate`, `reorg --structure` | `diff`, `report --json`, `replace`, `migrate`, `reorg` | can change the text below |
| Triple quotes or backticks over several lines | - (the writing commands stopped) | `diff`, `report --json` | stops |
| Quote never closed, or the last line's closing quote followed by more text | - (the writing commands stopped) | `diff`, `report --json` | stops |
| A name the tool does not read (`K = `, `K:`, `my-key=`) | - (`migrate`, `reorg`, `replace` stopped) | `diff`, `report --json` | stops for a quoted value; can change an unquoted one |

A cut here depends on what the later line looks like, as in the first table.

**Avoid it:** write every value as [the rule](../README.md#one-rule-for-values) says.

## 2. A line of a private key shown as a key name

**This can print part of a private key.** It happens to a line of a key block that looks like `name=`
or `name==`, which in a real key is normally the padded last line. The simplest case is a block whose
BEGIN and END lines are commented out while the body is not:

```sh
cd "$(mktemp -d)"
printf '# K=-----BEGIN PRIVATE KEY-----\nFAKEpemBodyLineXyz=\n# -----END PRIVATE KEY-----\n' > .env
printf 'Z=1\n' > other.env
env-toolkit diff .env other.env     # Only in .env: FAKEpemBodyLineXyz
env-toolkit report .env --json      # "key": "FAKEpemBodyLineXyz"
```

Tried with a mixed-case body line ending in `=`, the only body line:

| Layout | `diff`, `report --json` |
|---|---|
| BEGIN and END commented out, body not | print it |
| `# K=-----BEGIN ...`, body, no END | print it |
| `K=-----BEGIN X-----...` (dots), body, no END | print it |
| SSH2 style `K=---- BEGIN X ----`, body, with or without END | print it |
| Header, blank line, body, no END | print it |
| Header with a trailing `# note`, body, no END | print it |
| Header, `Proc-Type:` line, body, no END | print it |
| PuTTY key file, unquoted | print it |
| BEGIN line missing, END present, after `K=` (empty, or holding the first body line) | print it |
| Header, body, with or without END; dots with END; only the END line commented out | - |

`push`, `migrate`, `reorg --structure` and `replace` stopped on every unquoted layout in this table
(exit 1, nothing written).

Two exceptions were found:

- **A body line in upper case only** (`FAKEBODY=`, unlikely in a real key) is read as a key name.
  `push` still stopped. `replace` printed it in several layouts. `migrate` and `reorg` printed it and
  moved it away from its header, exit 0, in the commented-out, dots and SSH2 layouts without END.
- **A line such as `DB_X=1` between an empty `K=` and the body** (BEGIN line missing): `push` sends
  the empty `K=` line, exit 0, as in limit 1.

**Avoid it:** keep a private key as one quoted line with `\n` escapes (if the program that reads it
expands them), or as a quoted block that follows [the rule](../README.md#one-rule-for-values). To
disable a key block, comment out every line of it or delete it. Never comment out only the markers.

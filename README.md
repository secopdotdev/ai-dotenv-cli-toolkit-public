# AI dotenv CLI Toolkit

`env-toolkit` is a command-line tool for `.env` files. It upgrades them from a template, compares
them, tidies them, changes a host name in them and copies chosen keys to a server. Its reports name
keys and line numbers instead of values, so you, or an AI coding session, can work on a file without
asking the tool to show what is in it. That has exceptions, and the tool cannot stop anything else
from reading the file: see [Keeping credentials out of an AI coding session](#keeping-credentials-out-of-an-ai-coding-session).

| Command | What it does | Writes |
|---|---|---|
| `migrate` | Rebuild `.env` from its template and carry your values over | with `--apply` |
| `diff` | List the key names that are in one file and not the other | never |
| `reorg` | Move inline comments above their key, or order a file like another file | with `--apply` |
| `report` | Show key names, value shapes, duplicates and inline comments | never |
| `replace` | Replace one text with another inside values, for example after a domain move | with `--apply` |
| `push` | Copy chosen keys into an env file on another host over SSH | with `--apply` |

The command is `env-toolkit` and the Python package is `env_toolkit`. Python 3.11 or newer, standard
library only. It needs a POSIX system (it sets file modes and owners) and has been checked on Linux.
`push` also needs `ssh` here and `python3` on the remote host. As that remote `python3` it has been
run with Python 3.12, 3.13, 3.14 and a 3.15 beta; older versions were not tried.

## One rule for values

> **A value that is not one line, or one properly quoted string (`"` or `'`) whose closing quote is
> the last thing on its line, after a plain `NAME=` or `export NAME=`, can be cut short and can have
> parts of it printed, by any command, including with exit 0. A refusal is never guaranteed.**

Following the rule does not remove the other limits. **Read [Known limits](#known-limits) before you
use it on real secrets**: they include invisible characters that cut a one-line value (limit 3) and
remote errors that repeat a short value or a short piece of one (limit 7). The writing commands stop
on many badly written values, not on all of them, and they also stop on
[some ordinary files](#ordinary-files-that-are-refused).

## Install

From the top folder of a copy of this repository:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install .
env-toolkit --help
```

Or run it from the source tree without installing:

```sh
PYTHONPATH=src python3 -m env_toolkit --help
```

## What it solves

Every example uses made-up values and runs in an empty temporary folder, with `env-toolkit`
installed. `...` marks output left out. Full options are in [docs/commands.md](docs/commands.md).

### 1. You need to know what is in a `.env` without showing it

Opening the file puts every value on your screen. `report` shows key names, duplicate keys with their
line numbers, lines with inline comments, and each value only as `blank`, `placeholder` or `present`.
`diff` lists the key names that only one of two files has, for example to find what your `.env` is
missing. Neither writes anything.

```sh
cd "$(mktemp -d)"
printf 'DB_PASSWORD=fake-pass-1\nAPI_KEY=\nSITE_URL=changeme\nAPI_KEY=fake-key-2  # rotate me\n' > .env
printf 'DB_PASSWORD=\nAPI_KEY=\nSITE_URL=\nSMTP_HOST=\n' > .env.example
env-toolkit report .env
env-toolkit diff .env .env.example
```

```text
.env: 4 lines, 4 key-lines, 3 unique keys
DUPLICATE KEYS (1):
  API_KEY x2 — lines [2, 4]
INLINE COMMENTS (move above value), 1 lines:
  [4]
Key-value shape counts:
  present: 2
  blank: 1
  placeholder: 1
...
Only in .env (0):
Only in .env.example (1):
  SMTP_HOST
```

`report --json` adds one entry per key or unreadable line, and `--duplicates-only` stops after the
duplicates and inline comments. The shapes are a guess from the text (limit 7).

### 2. The template gained keys and your `.env` must follow

Copying a new `.env.example` over `.env` loses your values, and merging by hand is slow and puts them
on screen. `migrate` rebuilds `.env` from the template's lines and comments with your values filled
in. Keys the template lacks are kept in a marked section at the end, keys you set to blank or `none`
stay that way, and keys that still need a value are listed, with the template's comment as a hint when
one of `example`, `template`, `sample`, `dist` or `defaults` is a whole part of the template's file
name, split on `.`, `-` and `_` (`env.example` yes, `district.env` no).

The template is the first of `.env.example`, `.env.template`, `.env.sample`, `.env.dist`,
`.env.defaults`, `env.example`, `env.template`, `.env.example.txt` in the folder, or the file given
with `--template`.

```sh
cd "$(mktemp -d)"
printf '# database\nDB_PASSWORD=\n\n# mail\nSMTP_HOST=  # your mail server\nLOG_LEVEL=info\n' > .env.example
printf 'DB_PASSWORD=fake-pass-1\nOLD_FLAG=1\n' > .env
env-toolkit migrate            # preview: writes nothing
env-toolkit migrate --apply    # backs up to migrate.env, then rewrites .env
env-toolkit diff .env .env.example
```

```text
summary: template has 3 keys | carried over 1 | kept as set 0 | need input 1 | orphaned in backup 1 | renamed 0
...
  - OLD_FLAG
...
  - SMTP_HOST  # your mail server
DRY-RUN: nothing written. Re-run with --apply to perform the migration.
...
backed up .env -> migrate.env (0600)
wrote .env from .env.example (0600)
...
Only in .env (1):
  OLD_FLAG
```

Two things to know first. An old value that looks like a placeholder (`changeme`, `todo`,
`example.com` and others) is not carried over, and when a key occurs twice only the last one is kept
(both in limit 7). `migrate.env` keeps the file as it was.

### 3. Keys were renamed in the template

A renamed key would otherwise show up as one missing key and one leftover. `--renames` (or
`--renames-file` with a JSON object) moves the value to the new name.

```sh
cd "$(mktemp -d)"
printf 'DATABASE_PASSWORD=\n' > .env.example
printf 'DB_PASS=fake-pass-1\n' > .env
env-toolkit migrate --renames "DB_PASS=DATABASE_PASSWORD" --apply
env-toolkit diff .env .env.example
```

```text
  - DB_PASS -> DATABASE_PASSWORD
...
Only in .env (0):
Only in .env.example (0):
```

### 4. Comments sit on value lines, or the file has drifted out of order

`reorg --fix-inline` moves `KEY=value  # note` to a `# note` line above the key. `reorg --structure`
puts keys in the order and comment blocks of another file; keys only your file has go into a marked
block at the end, and keys only the other file has are reported, not invented.

```sh
cd "$(mktemp -d)"
printf '# app\nSITE_URL=\n\n# secrets\nAPI_KEY=\n' > .env.example
printf 'API_KEY=fake-key-1  # prod\nEXTRA=1\nSITE_URL=https://old.example\n' > .env
env-toolkit reorg --target .env --fix-inline --structure .env.example --apply
cut -d= -f1 .env               # names and comments only
```

```text
  inline comments split onto their own line: 1
  matched (reordered): 2
  drift (target-only, appended to trailing block): 1
    EXTRA
  comments NOT carried over (kept in the .bak only): line 1
...
# app
SITE_URL
...
# secrets
API_KEY
```

With `--structure`, the comments in the result come from the structure file. Comments of your file
that are not in the result, here `# prod`, are reported by line number and stay in `.env.bak`.
`reorg` stops on an unclosed quote, on a value left open and on a line that may be a piece of the value
above it, but not on every badly written value ([limit 1](#1-an-unquoted-value-split-over-two-lines)).

### 5. A domain or host name changed in many values

A plain search and replace also changes look-alike names and comments. `replace` changes values only
and respects name boundaries. The preview lists the keys in scope, not what would match; counts per
key are printed by `--apply`, after the file is written. `--apply` writes a backup first and checks
the result with a second, independent implementation before and after writing (see
[docs/design.md](docs/design.md)).

```sh
cd "$(mktemp -d)"
printf 'SITE_URL=https://old.example/app\nAPI_HOST=api.old.example\nCONTACT=team@notold.example\n' > .env
env-toolkit replace --env .env --from old.example --to new.example           # preview
env-toolkit replace --env .env --from old.example --to new.example --apply
```

```text
keys in scope (3):
  SITE_URL
  API_HOST
  CONTACT
DRY-RUN: nothing written. Counts are shown by --apply, which writes.
...
  SITE_URL: 1 changed, 0 skipped-ambiguous
  API_HOST: 1 changed, 0 skipped-ambiguous
total: 2 replacement(s) in 2 key(s)
...
skipped (no match): CONTACT
...
wrote .env; verified: only targeted values changed.
```

Matching is case-sensitive. Subdomains and paths do change: `app.old.example` and
`old.example/path`. `notold.example`, `my-old.example`, `my_old.example` and `old.example2` do not
match; `old.example.other` is left alone, and `--apply` counts it as ambiguous when it writes other
matches. `--keys` restricts the keys,
`--include-comments` also changes comments, `--no-word-boundary` is a plain substring replacement.
`replace` refuses a symlink, duplicate keys and a properly quoted value over several lines. For
values written any other way, see [the rule](#one-rule-for-values).
**Do not use it to change a secret:** `--from` and `--to` are command-line arguments (see below).

### 6. A few secrets must get to a server

Copying values by hand into a remote file puts them on your screen. `push` takes key
names, reads the lines from your local file and sends them on the standard input of `ssh`, not on its
command line. On the host it replaces every line for those keys, appends the missing ones, and keeps
the other lines and the file's mode and owner. If it cannot keep the owner, it changes nothing.

It refuses, exit 1, when a requested key is missing locally, when `--ssh-host` is empty or starts with
`-`, and when a value may not be whole, in your file or in the remote one. That last check does not
catch everything: a value that breaks [the rule](#one-rule-for-values) can still be sent cut, with
exit 0.

`ssh` can exit 0 for a host that never ran the script, such as a menu shell or a forced command. So
`push --apply` exits 0 only when the remote printed `MERGED:` or `UNCHANGED:`. Without that it exits
1: check the remote file.

```sh
cd "$(mktemp -d)" && mkdir bin
printf '#!/bin/sh\nshift\nexec "$@"\n' > bin/ssh && chmod 755 bin/ssh   # stand-in for ssh: runs here
printf 'API_KEY=fake-key-new\nLOCAL_ONLY=fake-local\n' > local.env
printf '# server\nAPI_KEY=fake-key-old\nPORT=8080\n' > server.env
PATH="$PWD/bin:$PATH" env-toolkit push --keys API_KEY --local-env local.env \
    --ssh-host user@host.example --remote-env "$PWD/server.env" --apply
cat server.env                  # shows the fake values, to check the result
```

```text
  found 1: API_KEY
...
  MERGED:API_KEY
# server
API_KEY=fake-key-new
PORT=8080
```

Without `--apply`, `push` does not connect. The remote file must already exist. Quote a `~` path so
that it means the remote home.

Before it replaces the remote file, `push` writes the old one to `<remote file>.pre-push.bak` (mode
`0600`) beside it and adds that name to `.gitignore` there. A later `push` that would change the file
is refused while the backup exists, unless you add `--force`, which overwrites it: **the earlier copy
is then gone**. When nothing would change, `push` says so and writes nothing.

### 7. A rewrite could damage the file

A value quoted over several lines, such as a key block, is easy to break with line-by-line editing,
and a line a script does not understand is easy to drop. `migrate`, `reorg` and `replace` are dry
runs until `--apply`. `migrate` and `reorg` keep a properly quoted value over several lines whole and
keep CRLF line ends (`replace` keeps CRLF too, but refuses a file with such a value). `reorg`,
`replace` and `push` keep a byte order mark; `migrate` does not. The example carries a key block over
unchanged, then adds a `KEY: value` line, on which `migrate` stops here; do not count on a stop for
badly written input ([the rule](#one-rule-for-values)).

```sh
cd "$(mktemp -d)"
printf 'PRIVATE_KEY=\nMODE=\n' > .env.example
printf 'PRIVATE_KEY="-----BEGIN EXAMPLE KEY-----\nFAKEbodyLine\n-----END EXAMPLE KEY-----"\nMODE=a\n' > .env
env-toolkit migrate --apply
cmp .env migrate.env && echo "key block unchanged"
printf 'MODE: fake-value\n' >> .env
env-toolkit migrate --apply --force
```

```text
key block unchanged
...
ERROR: .env has lines that cannot be read as KEY=value: line 5. Rewriting would lose them; fix or remove them first (reorg does not keep a commented-out line). Nothing written.
```

`migrate`, `reorg` and `push` follow a symlinked env file; `replace` refuses one. A rewrite breaks
hard links: the other name keeps the old content.

### 8. Secrets get committed, left world-readable or lost

Env files and their copies are easy to commit, and an interrupted write can leave half a file.
`migrate`, `reorg` and `replace` write to a temporary file in the same folder and rename it into
place, leave the env file and its backup at mode `0600`, and do not overwrite an existing backup
without `--force`. With `--apply` they also write `.gitignore` entries, but not always beside the env
file (below).

```sh
cd "$(mktemp -d)" && git init -q
printf 'API_KEY=\n' > .env.example
printf 'API_KEY=fake-key-1\n' > .env && chmod 644 .env
env-toolkit migrate --apply
stat -c '%a %n' .env migrate.env
git status --short
env-toolkit migrate --apply    # the backup exists: refused
```

```text
600 .env
600 migrate.env
?? .env.example
?? .gitignore
...
ERROR: backup migrate.env already exists (a prior migration?). Re-run with --force to overwrite it, or move it aside first.
```

The ignore entries cover `.env`, `migrate.env`, the backups (including a custom `--backup` name) and
the temporary files. Where they are written matters:

- `migrate` writes them in the `--dir` folder, and in the folder of a `--backup` placed elsewhere.
  An `--env` file in another folder gets no entry beside it: ignore it yourself.
- `reorg` writes them in the target's folder.
- `replace` writes them **only in the backup's folder**. With `--backup` pointing elsewhere, your
  `.env` gets no entry: ignore it yourself.

An env file with any other name, given with `--env` or `--target` (for example `prod.env` or
`.env.production`), is **not** added: ignore it yourself. An ignore entry only keeps git from adding
an untracked file; a file git already tracks stays tracked. No broad `.env.*` pattern is added, so
your template stays tracked. `--force` destroys the earlier backup.

## Keeping credentials out of an AI coding session

What an AI coding agent reads, and what its commands print, goes into the session's context. `cat`,
`grep` or an editor on a `.env` file puts the values there. `env-toolkit` answers the usual questions
(which keys exist, which are missing, which are still empty) by key name.

**It cannot stop an agent from reading the file.** Anything allowed to run `cat .env`, search the
folder or open the file sees every value. The same goes for the copies the tool makes, which hold
full values: `migrate.env`, `<target>.bak`, `<env>.pre-replace.bak`, any `--backup` name, and
`<remote file>.pre-push.bak` on the server. A
`.gitignore` entry only concerns git: it stops no one from reading the file. Block reading with your
agent's own permission or sandbox controls; this tool does not do that.

```sh
cd "$(mktemp -d)"
printf '# old value: fake-old-token\nAPI_TOKEN=fake-token-123  # prod\nDB_PASSWORD="fake pass 456"\n' > .env
env-toolkit report .env --json
```

```text
  "total_keys": 2,
...
      "key": "API_TOKEN",
      "shape": "present"
...
      "key": "DB_PASSWORD",
      "shape": "present"
```

No value and no comment text is in that output.

### What each command prints

| Command | Prints | Leaves out (exceptions below) |
|---|---|---|
| `report`, `report --json` | key names, line numbers, counts, value shapes, the path | values, comment text |
| `diff` | key names found in one file only, key counts, the paths | values, comment text |
| `migrate` | file and folder names, key names, renames, counts, line numbers of comments not carried over, and, for a template with an example-like file name (see 2 above), **the comment on or above each template key that still needs a value** | values |
| `reorg` | paths, key names, counts, line numbers | values, comment text |
| `replace` | the path and key names; with `--apply`, also match counts and file owner and mode | values |
| `push` | paths (the remote backup's too), host, key names, output of the remote script | values, unless the remote side echoes one (below) |

"Values are not printed" has exceptions. These are ways found in which a value, or a piece of one,
does reach the output. **They are examples, not a complete list.**

- **A value that breaks [the rule](#one-rule-for-values)**: for example split without quotes, badly
  quoted, in triple quotes or backticks, or under a name such as `my-key=`. A later line can print,
  for example as a key name ([limit 1](#1-an-unquoted-value-split-over-two-lines)).
- **A line that only reads as `name=` or `name==`**, such as a token ending in `=` pasted on a line
  of its own: `diff` and `report --json` can print it as a key name, and `replace`, `migrate` and
  `reorg` can too when it is in upper case.
- **Private-key blocks** that are incomplete, commented out in part, or in SSH2 or PuTTY format:
  `diff` and `report --json` can print a body line as a key name
  ([limit 2](#2-a-line-of-a-private-key-shown-as-a-key-name)).
- **A remote error** during `push` that repeats a short value, a short piece of one, an inline
  comment or a changed form of a value ([limit 7](#7-smaller-accepted-limits)).
- **Another file given as template or structure.** `migrate` prints comments as hints when `example`,
  `template`, `sample`, `dist` or `defaults` is a part of the file's name, so a file such as
  `live.sample` with secrets in its comments shows them. `migrate` and `reorg` can also print the key names of
  whatever file you name, including a piece of a secret that reads as a name.
- **A renames file.** If `--renames-file` names a JSON file whose values are secrets under your key
  names, `migrate` prints them as the new names, in a dry run too.
- **Text typed on the command line.** A bad `--renames` entry, a `--renames-file` name, a path that
  is not found and `--keys` names that are not found are repeated back. Unknown commands and options
  are not.

### Secrets on the command line

Only `replace` takes text on the command line that could be a secret: `--from` and `--to`. That text
is in the process list while the command runs, can stay in your shell history, and is part of the
session if an agent writes the command. `replace` has no option to read it from a file or from
standard input. **So do not use `replace` for a secret.** To set or rotate one, a person edits the
file in their own editor, outside the session. If a server needs it, `push` it by key name: `push`
takes only names and reads the values from the file.

### Commands to think about before an agent may run them

**`replace --apply` reveals whether a value contains the text you give. It is not a preview.** A wrong
guess writes neither the env file nor a backup and says `nothing to do`; a right one rewrites the
file, leaves a backup and prints counts. A program that may run it can therefore test guess after
guess, although no value is printed.

```sh
cd "$(mktemp -d)"
printf 'API_TOKEN=fake-token-123\n' > .env
env-toolkit replace --env .env --no-word-boundary --from fake-tox --to x --apply   # wrong guess
env-toolkit replace --env .env --no-word-boundary --from fake-tok --to x --apply   # right guess
```

```text
nothing to do: no replaceable matches; file untouched.
...
  API_TOKEN: 1 changed, 0 skipped-ambiguous
total: 1 replacement(s) in 1 key(s)
...
```

The preview (without `--apply`) prints no counts: in the runs tried, its output and exit code were the
same for a matching and a non-matching `--from`. With `--apply`, an existing backup and a backup or
file that cannot be written are refused before anything is matched. A write that fails for a reason
not checked beforehand (an I/O error, for example) is reported on a match only.

**`push --apply` sends values to whatever host and path it is given.** An agent allowed to run it can
move secrets off your machine. A `--ssh-host` that is empty or starts with `-` is refused.

It can also test a guess without writing anything. A remote error is withheld when it holds 6
characters in a row of a pushed value (all of a 4 or 5 character one), and the error names
`--remote-env`. So `push --apply --remote-env /nope/<guess>` shows, by whether the error is withheld,
whether the guess is in a value.

**Other options move secrets between files.** `migrate`, `reorg` and `replace` with `--apply` make new
plaintext copies (the backups above), and `push --apply` makes one on the server. `--backup` can name
any file, such as one your deny rules do not cover. `--template` and `--structure` can name a file
with secrets: `migrate --template` writes that file's lines, values included, into the `--env` file,
and `reorg --structure` writes its comments into the target.

A cautious arrangement, which you set up in your agent and which nothing here tests:

- Deny reading the env files and their backups.
- Let the agent run only `env-toolkit report` and `env-toolkit diff`. Neither has an option that
  writes, but both can print pieces of values (above and [Known limits](#known-limits)), from any
  file the agent names.
- Have a person approve every other `env-toolkit` command, in any spelling: options can be shortened
  (`--app` works as `--apply`), and `python3 -m env_toolkit` runs the same tool.
- The person checks the host and path given to `push`.
- Write every value as [the rule](#one-rule-for-values) says.

## Ordinary files that are refused

To avoid cutting a value that was split over lines, the writing commands stop on some files that are
perfectly good. They exit 1 and leave the env file as it was (`replace`, `migrate` and `reorg` name
line numbers, `push` names the key). Examples, not a complete list:

| Command | Refused | What gets past it |
|---|---|---|
| `push` | Below an unquoted value of a pushed key (or of the key it replaces on the server), before the next line it takes as its own: a blank key whose name is not upper-case with a `_` (`DEBUG=`, `PORT=`, `api_url=`), even after a blank line; a camelCase key (`smtpHost=x`); a comment with no space after `#` (`#Disabled`) | quote the value above |
| `push` | An unquoted placeholder such as `-----BEGIN your key-----` | quote it |
| `migrate`, `reorg` | A blank key in lower or mixed case (`url=`) or a camelCase key with a value (`apiKey=x`) that the template or structure does not have. `reorg --fix-inline` alone has no structure | give a blank key a value in lower case, use `UPPER_CASE`, or add the key to the template or structure |
| `replace` | The same keys, whether or not a template has them | the same, except the template |
| all four | An unclosed `"""`, `'''` or backtick | close it |
| all four (`push`: pushed or replaced keys) | Some unquoted values that look left open (not every such value is caught, see Known limits): it ends in a backslash, even with spaces or a ` # note` after it (`DIR=C:\fake\`); starts with `(`, `{` or `[`, or holds `$(` or `${` outside quotes, without the closing one on its line; starts `$'` or `$"` and does not close it; or has a lone quote mark (`O'Brien`) when a later line has a plain lone one too (`5'10`) | quote it: `'C:\fake\'`, `"O'Brien"` |
| all four (`push`: pushed or replaced keys) | A line indented further than the unquoted `KEY=value` line above it (comments are not checked) | give both the same indent |
| `push` | A pushed or replaced key on the line below one that ends in a backslash; a key to append when the remote file's last line ends in one | remove that backslash |
| `reorg --fix-inline` | A shell line such as `source ./x` or an `if` block (`set -a` and `export NAME` are taken) | take the shell lines out of the env file |

## Exit codes

| Command | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| `migrate` | done, or preview | refused or failed | usage error, folder or template not found, bad renames | - |
| `diff`, `report` | done | file cannot be read | usage error, file not found | - |
| `reorg` | done, or preview | refused or failed | usage error, file not found, no mode given | - |
| `replace` | done, preview, or nothing to do | refused before writing (also: file not found) | usage error | failed after writing began; the backup path is printed and nothing is restored |
| `push` | done, preview, or nothing to change | refused (also: the remote backup exists), the remote step failed, or the remote did not confirm the merge | usage error, local file not found, no keys | - |

## Known limits

Other documents refer to these numbers. The full tables and reproductions for limits 1 and 2 are in
[docs/known-limits.md](docs/known-limits.md). What is listed for them is what was seen:
**examples, not a complete list**. A dash, or a command that is not named, never means that the
command is safe there.

**Not tested against a real server:** the `push` tests and the `push` example above use a stand-in for
`ssh` that runs the remote script on the same machine. Nothing in this repository runs `push` over a
real SSH connection. Try it on a throwaway file on your own host first.

### 1. An unquoted value split over two lines

**This can cut a value short with exit 0, and can print part of the secret as a key name.** It
happens when a value without quotes is split over two or more lines and a later line can be read as a
line of its own.

The writing commands refuse a first line that says it goes on (a trailing backslash, a bracket or
quote left open) and a second line, other than a comment, indented further than the first, in the
forms listed under [ordinary files that are refused](#ordinary-files-that-are-refused).

Some forms that a reader can see are open are not among them. Two examples, cut the same way when the
second line reads as a line of its own: a quote opened inside the value that closes after a ` #`
(`K=pre"FAKEfirst`, then `tail=x # y"`), and a bracket opened inside the value (`K=a{"b":"c",`,
then `tail=x}`). `push` sends the first line only, `migrate` and `reorg --structure` move the second
line away from `K`, and `reorg --fix-inline` moves the quote form's `# y"` out of the value. `diff`
and the `replace` preview list `tail` as a key. `migrate` also drops the ` # y"` part.
Also seen to cut: `$(` or `${` opened inside quotes within the value (`K=a"$(echo FAKEfirst"`, then `tail=x")"`), and a quote opened inside the value that closes after a backslash, beside the other quote mark, or in a line starting with `#`. These are examples, not a complete list.

The table is for a first line with none of the signs listed as refused, and a value split over **exactly two adjacent
lines** at the same indent. Below, `tail` is letters, digits or `_`, starting with a letter or `_`.

| Second line | Seen to cut (exit 0, the value is shorter) | Seen to print the second line |
|---|---|---|
| `name=text`, the name all upper-case, all lower-case or holding `_` | `push`, `migrate`, `reorg --structure` | `diff`, `report --json`, `replace`, `migrate`, `reorg` |
| `TAIL=` in upper case (`push` cuts only when the name has a `_`) | `push`, `migrate`, `reorg --structure` | `diff`, `report --json`, `replace`, `migrate`, `reorg` |
| `TAIL==` in upper case | `migrate`; with a line between, also `reorg --structure` | `diff`, `report --json`, `replace`, `migrate` |
| `tail=`, `tail==`, `tail==text` or `Tail=text` (a name not all upper-case) | - | `diff`, `report --json` |
| a comment (`# text`; `#text` cuts in `migrate` and `reorg` only) | `push`, `migrate`, `reorg --structure` | - |
| `[tail]`, `export tail`, `set -tail`, `tail =`, `a.tail=` | `push` | `replace` (`a.tail=`) |

With more than two lines the table does not hold. With a middle line such as `DB_NAME=` or
`name=text`, `push` sent the first line only in every shape tried.

A value whose quote closes before its end breaks the same way: with `K="a"b`, or a complete quoted
first line and more of the value below it, `push`, `migrate` and `reorg --structure` have cut a value,
and `diff`, `report --json`, `replace`, `migrate` and `reorg` have printed it. With triple quotes,
backticks or a quote never closed, the writing commands stopped in the shapes tried, and `diff` and
`report --json` printed the later line.

What a cut leaves behind:

- After a `push` cut the local file still has the whole value, and the remote's old file is in
  `<remote file>.pre-push.bak` until a later `push` with `--force`. A `push` over a remote file that
  already holds a wrapped value can also leave its old second line behind (`faketail=text` or a
  comment).
- After a `migrate` or `reorg` cut the original is in `migrate.env` or `<target>.bak`, until a run
  with `--force` overwrites it.

**Avoid it:** write every value as [the rule](#one-rule-for-values) says.

### 2. A line of a private key shown as a key name

**This can print part of a private key.** It happens to a line of a key block that looks like `name=`
or `name==` (normally the padded last line), seen with: markers commented out, no END or BEGIN line, a
blank line inside, or SSH2 or PuTTY format without quotes.

- **Seen to print:** `diff` and `report --json` in most of those layouts.
- With a mixed-case body line, `push`, `migrate`, `reorg --structure` and `replace` stopped on every
  unquoted layout tried. A body line in upper case only is read as a key name: `replace`, `migrate`
  and `reorg` can print it, and `migrate` and `reorg` can move it away from its header.
- With the BEGIN line missing, an empty `K=` and a line such as `DB_X=1` before the body, `push`
  sends the empty `K=` line, exit 0.

After a cut, the same copies survive as in limit 1. **Avoid it:** keep a private key as a quoted
block that follows [the rule](#one-rule-for-values), or as one quoted line with `\n` escapes if the
program that reads it expands them. Comment out every line of a key block, or delete it; never only
the markers.

### 3. An invisible character can cut an unquoted value

Characters such as a non-breaking space (U+00A0), a line separator (U+2028) or U+001C are treated
like ordinary spaces in an unquoted value by some commands. `push` refuses such a value. Each of these
exits 0:

- At the **end** of a value: `migrate` writes the value without it.
- At the **start** of a value: `migrate` writes the value without it (seen with U+00A0).
- **Before a `#`** inside a value: the `#` then reads as the start of a comment. `migrate` drops the
  rest of the value (it reports a comment not carried over), and `reorg --fix-inline` moves the rest
  to a comment line above the key.

`migrate.env` or `.env.bak` keeps the original.

```sh
cd "$(mktemp -d)"
printf 'K=\n' > .env.example
printf 'K=FAKEvalue\302\240\n' > .env    # ends in U+00A0
env-toolkit migrate --apply             # exit 0; .env now ends the value at FAKEvalue
```

**Avoid it:** quote the value. `K="..."` keeps the character, at the start, the end or before `#`.

### 4. A double-quoted value ending in a backslash reads as unclosed

`K="C:\fake\"` reads as an unclosed quote, so it is not a properly quoted string and
[the rule](#one-rule-for-values) applies. With other lines after it, it can also join them into one
value (limit 5). With nothing after it, as below, `migrate` stops:

```sh
cd "$(mktemp -d)"
printf 'K="C:\\fake\\"\n' > .env && printf 'K=\n' > .env.example
env-toolkit migrate                     # exit 1: line 1 cannot be read
```

**Avoid it:** use single quotes: `K='C:\fake\'`.

### 5. A missing closing quote can join two lines into one value

In the file below, everything from the first quote to the second is one value, `K`. `migrate` exits 0,
keeps both lines inside `K`, and adds `Z` from the template as if you had never set it: `Z` is no
longer a key of its own.

```sh
cd "$(mktemp -d)"
printf 'K=\nZ=\n' > .env.example
printf 'K="fake-open\nZ=fake-live"\n' > .env
env-toolkit report .env                 # one key, although two were meant
```

`reorg --fix-inline` stops on a quote that is never closed. On a value split in the ways of limit 1
(for example `K="a"b` followed by `x=1 # note`), it can still move text after a ` #` to a line of its
own, exit 0. The original is in `<target>.bak`.

**Avoid it:** close your quotes, and check that `report` lists every key you expect.

### 6. A stray quote makes large files slow

With one unclosed quote near the top, `report` took about 1 second for 1,000 lines, 4 seconds for
2,000 and 16 seconds for 4,000 on one machine. **Avoid it:** fix the quote.

### 7. Smaller accepted limits

- A remote error can repeat a short piece of a value: values under 4 characters, and pieces shorter
  than 6 characters of longer values, are not withheld; in an escaped repeat, backslashes may not
  count towards these lengths. Only a repeat of the value as written, or with backslash escapes as
  Python writes them (`\'`, `\\`, `\xe9`), is looked for: an inline comment repeated without the
  value, or a value the remote side changes or encodes another way (to upper case or base64, for
  example), is **printed**.
- `push` checks only the remote keys it replaces, and a trailing backslash on the last line. A key
  appended below another remote line that leaves a bracket or quote open (`B=(`) is reported
  `MERGED`, although a shell reads it as part of that value.
- `migrate` treats these old values as "not set" and writes the template's value instead, without
  naming them: `changeme`, `change-me`, `changme`, `todo`, `tbd`, `xxx`, `xxxx`, `your-value-here`,
  `replace-me`, `replaceme`, `null`, anything starting `your-` or `your_`, anything in `<...>`,
  anything containing `yourdomain.com`, `your-tenant` or a `your-...ts.net` name, and exactly
  `example.com`, `.org` or `.net` (letter case is ignored). The old value stays in `migrate.env`.
- When a key occurs twice, `migrate` and `reorg --structure` keep only the last assignment and do not
  say so. The earlier one stays in the backup. Run `report --duplicates-only` first.
- A blank lower-case key such as `url=` placed directly under an unquoted value of exactly 64 or 76
  base64 characters is read as the wrapped end of that value: `diff` and `report --json` do not list
  it, and `replace` and `push` stop on it. Put a blank line between them.
- `reorg --structure`: an odd line in the **structure** file that does not directly follow a `KEY=`
  line (for example after a blank line or a comment, or `K = {`, `K: |`) is written into the target.
- `reorg --structure` can stop (nothing written) on a structure file with a divider or shell line
  such as `---` or `unset X` directly under a `KEY=` line, or a blank lower-case key under a base64
  value or bare key header that the target does not set.
- Unusual private-key shapes can also hide a blank key: in `K=-----BEGIN X-----` followed by
  `url=`, `diff` does not list `url`.
- `reorg --fix-inline` can put a moved comment between an odd line (such as `set -a`) and the key
  below it. No value changes.
- With `--renames`, if the old and new keys hold values that differ only in quotes, the old key is
  reported as not carried over. The notice is misleading; the value is the same.
- A `push` whose remote process is killed in the middle can leave `.envtk-*.tmp` files beside the
  remote file, holding the old or the new content. The remote `.gitignore` entry does not cover them.
  Delete them.
- The `report` shapes are a guess from the text: a real value containing, for example, `replace` or
  `<` shows as `placeholder`.

## Develop

Tests need [uv](https://docs.astral.sh/uv/) and `git` on the PATH.

```sh
uv sync
uv run pytest tests -q
uv run ruff check .
uv run pyright
```

## License

MIT, see [LICENSE](LICENSE).

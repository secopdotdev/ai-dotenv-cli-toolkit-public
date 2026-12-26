"""env-toolkit CLI — migrate, diff, reorg, report on, and push .env files.

`migrate` workflow (STAGE -> PAUSE -> SUBMIT; dry-run is the default because
this rewrites a live .env):

  1. Ensure .gitignore excludes .env, migrate.env and the backup and temporary names.
  2. Back up the current .env -> migrate.env (mode 0600).
  3. Rebuild .env from the template, carrying every matching value over from the
     backup. Template comments/layout/ordering are preserved. An optional
     --renames mapping migrates old key names to new ones before carry-over.
  4. Report keys that still need a value (present in neither the template as a
     real value nor the backup) with the template's own hint for each — key
     names only, not values.

Every subcommand treats secret VALUES as opaque: reports print key names,
counts, and value "shapes" only. Values are not printed, except in the cases
under "Known limits" in the README.

Run `migrate`/`reorg`/`push` without --apply first to preview; re-run with
--apply to write.
"""
from __future__ import annotations

import argparse
import codecs
import errno
import inspect
import json
import os
import re
import stat
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from . import core, fsutil, verifier
from . import replace as rp_mod
from .core import (
    DiffReport,
    analyze_structure,
    cut_off_keys,
    diff_keys,
    extract_keys,
    fix_inline_comments,
    line_span,
    logical_lines,
    parse_env,
    rebuild_env,
    reorder,
    split_lines,
    split_value,
    unreadable_lines,
)


def _parse_renames(raw: str | None, raw_file: str | None) -> dict[str, str] | None:
    """Parse --renames "OLD=NEW,OLD2=NEW2" and/or --renames-file path.json into
    a single {old: new} mapping. Returns None when neither is given."""
    renames: dict[str, str] = {}
    if raw_file:
        data = json.loads(Path(raw_file).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"--renames-file must contain a JSON object: {raw_file}")
        renames.update({str(k): str(v) for k, v in data.items()})
    if raw:
        for pair in raw.split(","):
            pair = pair.strip()
            if not pair:
                continue
            if "=" not in pair:
                raise ValueError(f"--renames entry missing '=': {pair!r}")
            old, new = pair.split("=", 1)
            renames[old.strip()] = new.strip()
    return renames or None


class _QuietParser(argparse.ArgumentParser):
    """argparse echoes typed arguments in some errors; operator-typed text may be a
    secret pasted by mistake, so only 'required arguments' errors keep detail."""

    def error(self, message: str):  # type: ignore[override]
        self.print_usage(sys.stderr)
        if message.startswith("the following arguments are required"):
            print(f"{self.prog}: error: {message}", file=sys.stderr)
        else:
            print(f"{self.prog}: error: invalid arguments (details withheld)", file=sys.stderr)
        raise SystemExit(2)


def _build_parser() -> argparse.ArgumentParser:
    p = _QuietParser(
        prog="env-toolkit",
        description="Migrate, diff, reorg, report on, replace in, and push .env files. "
        "Values are not printed, except in the cases under 'Known limits' in the README.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    m = sub.add_parser("migrate", help="Migrate .env onto the latest template")
    m.add_argument(
        "--dir", default=".", help="Project directory holding .env + template (default: .)"
    )
    m.add_argument(
        "--template",
        default=None,
        help="Template filename (default: auto-detect .env.example/.template/.sample/...)",
    )
    m.add_argument("--env", default=".env", help="Live env filename (default: .env)")
    m.add_argument(
        "--backup", default="migrate.env", help="Backup filename (default: migrate.env)"
    )
    m.add_argument(
        "--apply",
        action="store_true",
        help="Actually write files. Without it, preview only (dry-run).",
    )
    m.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing backup file if present.",
    )
    m.add_argument(
        "--renames",
        default=None,
        help="Comma-separated OLD=NEW key rename pairs applied before carry-over "
        '(e.g. "OLD_KEY=NEW_KEY,OTHER_OLD=OTHER_NEW"). Caller-supplied only — '
        "env-toolkit ships no built-in renames.",
    )
    m.add_argument(
        "--renames-file",
        default=None,
        help="Path to a JSON object file of {\"OLD\": \"NEW\", ...} rename pairs. "
        "Merged with --renames when both are given (--renames wins on conflict).",
    )

    d = sub.add_parser(
        "diff", help="Key-name diff of two env-shaped files (exceptions: README, Known limits)"
    )
    d.add_argument("file_a")
    d.add_argument("file_b")

    r = sub.add_parser(
        "reorg", help="Fix inline comments and/or reorder a target env file to match a structure"
    )
    r.add_argument("--structure", help="Read-only file whose block/key order is the target shape")
    r.add_argument("--target", required=True, help="File to fix/reorder")
    r.add_argument(
        "--fix-inline",
        action="store_true",
        help="Split inline trailing comments onto their own line above the KEY= line",
    )
    r.add_argument(
        "--apply",
        action="store_true",
        help="Actually write --target (with a .bak alongside). Without it, preview only.",
    )

    r.add_argument("--force", action="store_true", help="Overwrite an existing .bak")

    rp = sub.add_parser(
        "report", help="Redacted report of an env-shaped file (exceptions: README, Known limits)"
    )
    rp.add_argument("path")
    rp.add_argument("--duplicates-only", action="store_true")
    rp.add_argument("--json", action="store_true")

    ps = sub.add_parser(
        "push", help="Push a named subset of KEY=value lines to a remote host's env over SSH"
    )
    ps.add_argument(
        "--keys", required=True, help="Comma-separated KEY names to push"
    )
    ps.add_argument("--local-env", required=True, help="Local env file to read values from")
    ps.add_argument("--ssh-host", required=True, help="e.g. user@remote-host")
    ps.add_argument(
        "--remote-env",
        required=True,
        help="Path to the remote env file, as seen on the remote host",
    )
    ps.add_argument(
        "--apply",
        action="store_true",
        help="Actually push + merge on the remote host. Without it, preview only.",
    )
    ps.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing <remote-env>.pre-push.bak on the remote host.",
    )

    rx = sub.add_parser(
        "replace",
        help="Replace OLD with NEW inside VALUES of KEY=value lines "
        "(reports key names; exceptions: README, Known limits)",
    )
    rx.add_argument("--env", required=True, help="Env file to edit")
    rx.add_argument("--from", dest="old", required=True, help="Text to replace (OLD)")
    rx.add_argument("--to", dest="new", required=True, help="Replacement text (NEW)")
    rx.add_argument("--keys", default=None, help="Comma-separated KEY names to restrict to")
    rx.add_argument(
        "--include-comments",
        action="store_true",
        help="Also replace inside comments (full-line comments, and inline comments of "
        "targeted keys). Default: comments untouched.",
    )
    rx.add_argument(
        "--word-boundary",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Default on: OLD matches only when not preceded by [A-Za-z0-9_-]. "
        "--no-word-boundary = plain substring. Always case-sensitive.",
    )
    rx.add_argument(
        "--backup", default=None, help="Backup path (default: <env>.pre-replace.bak)"
    )
    rx.add_argument("--force", action="store_true", help="Overwrite an existing backup file")
    rx.add_argument("--apply", action="store_true", help="Write. Without it, preview only.")
    return p


def _report_unreadable(path: Path, text: str, template_text: str = "", declared: str = "") -> bool:
    """Name (by number only) the lines a rewrite would lose; True if there are any.

    A line copied unchanged from the template is not lost: the rebuild writes it again.
    A line that looks like a wrapped tail is a key if `declared` (or the template) has it.
    """
    physical = split_lines(text)
    from_template = {line.strip() for line in split_lines(template_text)}
    known = {line.strip() for line in split_lines(declared or template_text)}
    tails = core.wrapped_tails(text)
    bad = []
    for n in unreadable_lines(text):
        line = physical[n - 1].strip()
        if n in tails:
            lost = line not in known
        else:
            # Never an assignment line: an open quote or PEM header there hides what follows it.
            lost = line not in from_template or bool(core._ASSIGN.match(line))
        if lost:
            bad.append(n)
    if bad:
        print(
            f"ERROR: {path.name} has lines that cannot be read as KEY=value: "
            f"{', '.join(f'line {n}' for n in bad)}. Rewriting would lose them; "
            "fix or remove them first (reorg does not keep a commented-out line). Nothing written.",
            file=sys.stderr,
        )
    return bool(bad)


def _report_unclear(path: Path, bad: list[int]) -> bool:
    """Refuse, by line number only, lines that may be a piece of a secret; True if there are any."""
    if bad:
        print(
            f"ERROR: {path.name} has lines that may be a piece of the value above them, or leave "
            f"a value open: {', '.join(f'line {n}' for n in bad)}. Quote that value or fix it. "
            "Nothing written.",
            file=sys.stderr,
        )
    return bool(bad)


def _same_file(a: Path, b: Path) -> bool:
    return a.resolve() == b.resolve() or (a.exists() and b.exists() and a.samefile(b))


# A template's comments are printed as hints only when its file is plainly an example: one of
# these is a whole part of its name, between `.`, `-` and `_`.
_EXAMPLE_WORDS = frozenset({"example", "template", "sample", "dist", "defaults"})


def _cmd_migrate(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    if not directory.is_dir():
        print(f"ERROR: not a directory: {directory}", file=sys.stderr)
        return 2

    env_path = directory / args.env
    backup_path = directory / args.backup

    try:
        template_path = fsutil.find_template(directory, args.template)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        renames = _parse_renames(args.renames, args.renames_file)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: invalid --renames/--renames-file: {exc}", file=sys.stderr)
        return 2

    # The backup is written over: it must not be the live file or the template.
    for other in (env_path, template_path):
        if _same_file(backup_path, other):
            return _refuse(f"--backup names {other.name}; choose another file. Nothing written.")
    if "\n" in backup_path.name or "\r" in backup_path.name:
        return _refuse("--backup name holds a line break, so git cannot ignore it")

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"env-toolkit migrate [{mode}]  dir={directory}")
    print(f"  template : {template_path.name}")
    print(f"  env      : {env_path.name}  ({'exists' if env_path.is_file() else 'MISSING'})")
    print(f"  backup   : {backup_path.name}")
    print()

    old_text = _read_utf8(env_path, newline="") if env_path.is_file() else ""
    template_text = _read_utf8(template_path, newline="")
    if old_text is None or template_text is None:
        return 1
    # Before anything is printed: a line that cannot be read may hold part of a secret.
    # The live file or its backup, named as the template, vouches for nothing.
    live = any(_same_file(template_path, p) for p in (env_path, backup_path))
    vouching = "" if live else template_text
    if _report_unreadable(env_path, old_text, vouching):
        return 1
    declared = set(parse_env(vouching)) | set(renames or {}) | set((renames or {}).values())
    known = {line.strip() for line in split_lines(vouching)}
    if _report_unclear(env_path, core.unclear_lines(old_text, declared, known)):
        return 1
    name_parts = re.split(r"[._-]", template_path.resolve().name.lower())
    show_hints = not live and not _EXAMPLE_WORDS.isdisjoint(name_parts)

    # 1. gitignore
    # A custom backup name is ignored too, in the folder that will hold it.
    custom = () if backup_path == directory / "migrate.env" else (backup_path.name,)
    beside = backup_path.parent == directory
    missing_gi = fsutil.ensure_gitignore(directory, args.apply, names=custom if beside else ())
    if not beside:
        missing_gi += fsutil.ensure_gitignore(backup_path.parent, args.apply, names=custom)
    if missing_gi:
        verb = "added" if args.apply else "would add"
        print(f"gitignore: {verb} {', '.join(missing_gi)}")
    else:
        print("gitignore: OK (secret-bearing names already ignored)")

    # 2. read current env (may be absent — first-time setup)
    old_values = parse_env(old_text)

    # 3. rebuild
    first_end = re.search(r"\r\n|\n", old_text or template_text)
    eol = first_end.group() if first_end else "\n"
    new_text, report = rebuild_env(
        template_text, old_values, renames=renames, eol=eol, exported=core.exported_keys(old_text)
    )
    _report_dropped_comments(old_text, new_text, backup_path.name)

    print()
    print(
        f"summary: template has {report.template_keys} keys | "
        f"carried over {len(report.carried_over)} | "
        f"kept as set {len(report.kept_as_set)} | "
        f"need input {len(report.missing)} | "
        f"orphaned in backup {len(report.orphans)} | "
        f"renamed {len(report.renamed)}"
    )

    if report.kept_as_set:
        print()
        print("Kept as set (deliberately blank/none in your old .env, carried as-is):")
        for k in report.kept_as_set:
            print(f"  - {k}")

    if report.renamed:
        print()
        print("Renamed keys migrated (old -> new, value carried):")
        for old, new in report.renamed:
            print(f"  - {old} -> {new}")

    if report.dropped:
        print()
        kept_in = f"kept in {backup_path.name} only"
        print(f"Old values NOT carried over (new key already set; {kept_in}):")
        for old in report.dropped:
            print(f"  - {old}")

    if report.orphans:
        print()
        print("Carried over as EXTRAS (in your old .env, not in the template) — appended")
        print("to the new .env so no live value is lost. Review + prune any deprecated:")
        for k in report.orphans:
            print(f"  - {k}")

    if report.missing:
        print()
        print("ACTION REQUIRED — these keys have no value in your old .env and only a")
        print("placeholder in the template. Edit .env and set each (hint from template):")
        for key, hint in report.missing:
            print(f"  - {key}" + (f"  # {hint}" if hint and show_hints else ""))
        if not show_hints and any(hint for _, hint in report.missing):
            print("  (template comments not shown: the template is not an example file)")
    else:
        print()
        print("No missing values — every template key was satisfied from your backup.")

    if not args.apply:
        print()
        print("DRY-RUN: nothing written. Re-run with --apply to perform the migration.")
        return 0

    # 4. SUBMIT — backup then write
    if backup_path.exists() and not args.force:
        print(
            f"\nERROR: backup {backup_path.name} already exists (a prior migration?). "
            "Re-run with --force to overwrite it, or move it aside first.",
            file=sys.stderr,
        )
        return 1
    backed_up = env_path.is_file()
    if backed_up:
        _write_backup(backup_path, env_path)
        print(f"\nbacked up {env_path.name} -> {backup_path.name} (0600)")
    try:
        _warn_owner(fsutil.write_secure(env_path, new_text))
    except OSError as exc:
        hint = f" {backup_path.name} was written; re-run with --force." if backed_up else ""
        return _refuse(f"cannot write {env_path.name}: {exc.strerror}.{hint}")
    print(f"wrote {env_path.name} from {template_path.name} (0600)")
    print("Done. Review .env, fill any ACTION REQUIRED keys, then deploy.")
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    a_path, b_path = Path(args.file_a), Path(args.file_b)
    for p in (a_path, b_path):
        if not p.is_file():
            print(f"ERROR: not found: {p}", file=sys.stderr)
            return 2

    report: DiffReport = diff_keys(
        a_path.read_text(encoding="utf-8-sig", errors="replace"),
        b_path.read_text(encoding="utf-8-sig", errors="replace"),
    )

    print(f"{a_path}: {report.a_count} keys")
    print(f"{b_path}: {report.b_count} keys")
    print(f"\nOnly in {a_path} ({len(report.only_a)}):")
    for k in report.only_a:
        print(f"  {k}")
    print(f"\nOnly in {b_path} ({len(report.only_b)}):")
    for k in report.only_b:
        print(f"  {k}")
    return 0


def _backup_path(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".bak")


def _warn_owner(warning: str | None) -> None:
    if warning:
        print(f"WARNING: ownership mismatch, {warning}. Fix with chown.", file=sys.stderr)


def _write_backup(backup: Path, source: Path) -> None:
    """Byte copy of `source`, with its owner. A symlink at `backup` is replaced, not followed."""
    st = os.stat(source)
    _warn_owner(
        fsutil.write_secure_bytes(backup, source.read_bytes(), (st.st_uid, st.st_gid))
    )


def _read_utf8(path: Path, newline: str | None = None) -> str | None:
    """Read strictly: a replaced byte would be written back over the real value."""
    try:
        with path.open(encoding="utf-8-sig", newline=newline) as f:
            return f.read()
    except UnicodeDecodeError:
        print(f"ERROR: {path.name} is not valid UTF-8; nothing written", file=sys.stderr)
        return None


def _comments(text: str) -> list[tuple[int, str]]:
    """(line number, comment) for every full-line and inline comment."""
    out: list[tuple[int, str]] = []
    number = 1
    for line in logical_lines(text):
        s = line.strip()
        if s.startswith("#"):
            out.append((number, s))
        elif "=" in s:
            comment = split_value(s.split("=", 1)[1])[1].strip()
            if comment:
                out.append((number, comment))
        number += line_span(line)
    return out


def _report_dropped_comments(before: str, after: str, backup: str) -> None:
    """Say which comments the new file will not have, by line number only."""
    kept = Counter(comment for _, comment in _comments(after))
    dropped = []
    for n, comment in _comments(before):
        if kept[comment]:
            kept[comment] -= 1
        else:
            dropped.append(f"line {n}")
    if dropped:
        print(f"  comments NOT carried over (kept in {backup} only): {', '.join(dropped)}")


def _cut_off_lines(text: str, declared: Callable[[str], bool]) -> list[int]:
    """Numbers of the lines where a value starts that cannot be read whole."""
    # A tail-shaped line that `declared` vouches for (`url=`) is a key, not the rest of a value.
    tails = core.wrapped_tails(text)
    cut = cut_off_keys(
        "\n".join(
            "#" if n in tails and declared(line.strip()) else line
            for n, line in enumerate(core.split_lines(text), 1)
        )
    )
    number, cut_lines = 1, []
    for line in logical_lines(text):
        m = core._ASSIGN.match(line.strip())
        if m and m.group("key") in cut:
            cut_lines.append(number)
        number += core.line_span(line)
    return cut_lines


def _cmd_reorg(args: argparse.Namespace) -> int:
    target = Path(args.target)
    if not target.is_file():
        print(f"ERROR: not found: {target}", file=sys.stderr)
        return 2
    if not args.fix_inline and not args.structure:
        print("ERROR: reorg needs --fix-inline and/or --structure", file=sys.stderr)
        return 2

    text = _read_utf8(target, newline="")
    if text is None:
        return 1
    lines = logical_lines(text)
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"env-toolkit reorg [{mode}]  target={target}")

    structure = Path(args.structure) if args.structure else None
    structure_text = ""
    if structure:
        if not structure.is_file():
            print(f"ERROR: not found: {structure}", file=sys.stderr)
            return 2
        read = _read_utf8(structure)
        if read is None:
            return 1
        structure_text = read
        # The target named as its own structure vouches for nothing.
        vouching = "" if _same_file(structure, target) else structure_text
        # A line copied from the structure file is written back by the reorder.
        if _report_unreadable(target, text, vouching, declared=vouching):
            return 1
        known = {line.strip() for line in split_lines(vouching)}
        unclear = core.unclear_lines(text, set(parse_env(vouching)), known)
    else:
        # An open quote or key block: --fix-inline would split what is inside it.
        physical = split_lines(text)
        opened = {n for n in unreadable_lines(text) if core._ASSIGN.match(physical[n - 1].strip())}
        unclear = sorted(opened | set(core.unclear_lines(text)))
    # Before anything else is printed or changed.
    if _report_unclear(target, unclear):
        return 1

    if args.fix_inline:
        lines, fixed = fix_inline_comments(lines)
        print(f"  inline comments split onto their own line: {fixed}")

    if structure:
        structure_lines = logical_lines(structure_text)
        # The structure too: the extra lines of a value it cannot hold would land in the target.
        # A structure file cannot vouch for its own tail: only a key the target sets does.
        in_structure = {line.strip() for line in core.split_lines(structure_text)}
        in_target = core.parse_env(text)

        def target_sets(line: str) -> bool:
            m = core._ASSIGN.match(line)
            return bool(m) and m.group("key") in in_target

        for path, source, declared in (
            (target, text, in_structure.__contains__),
            (structure, structure_text, target_sets),
        ):
            cut_lines = _cut_off_lines(source, declared)
            if cut_lines:
                return _refuse(
                    "cannot read the whole value that starts at "
                    f"{', '.join(f'line {n}' for n in cut_lines)} of {path.name}. Nothing written."
                )
        lines, report = reorder(structure_lines, lines)
        # Against the file as read: --fix-inline must not split an odd line off either.
        moved = core.moved_odd_lines(logical_lines(text), lines)
        if moved:
            return _refuse(
                f"reordering would move {', '.join(f'line {n}' for n in moved)} of "
                f"{target.name} away from its neighbours. Nothing written."
            )
        print(f"  matched (reordered): {report.matched_keys}")
        if report.drift_keys:
            print(f"  drift (target-only, appended to trailing block): {len(report.drift_keys)}")
            for k in report.drift_keys:
                print(f"    {k}")
        if report.missing_keys:
            print(
                f"  missing (in structure, absent from target — left out, not fabricated): "
                f"{len(report.missing_keys)}"
            )
            for k in report.missing_keys:
                print(f"    {k}")

    _report_dropped_comments(text, "\n".join(lines), "the .bak")

    if not args.apply:
        print("\nDRY-RUN: nothing written. Re-run with --apply to write.")
        return 0

    bak = _backup_path(target)
    if bak.exists() and bak.samefile(target):
        return _refuse(f"{target} and its backup {bak} are the same file. Nothing written.")
    if os.path.lexists(bak) and not args.force:
        return _refuse(
            f"backup {bak} already exists; use --force to overwrite or move it aside. "
            "Nothing written."
        )
    if "\n" in bak.name or "\r" in bak.name:
        return _refuse("--target name holds a line break, so git cannot ignore its backup")
    fsutil.ensure_gitignore(target.parent, apply=True, names=(bak.name,))
    # The rewrite keeps the file's BOM and line ends.
    bom = "\ufeff" if target.read_bytes().startswith(codecs.BOM_UTF8) else ""
    first_end = re.search(r"\r\n|\r|\n", text)
    eol = first_end.group() if first_end else "\n"
    _write_backup(bak, target)
    new_text = bom + eol.join(lines) + eol
    _warn_owner(fsutil.write_secure(target, new_text))
    print(f"\nwrote {target} (backup at {target}.bak)")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if not path.is_file():
        print(f"ERROR: not found: {path}", file=sys.stderr)
        return 2

    report = analyze_structure(path.read_text(encoding="utf-8-sig", errors="replace"))
    report["path"] = str(path)

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    print(
        f"{report['path']}: {report['total_lines']} lines, "
        f"{report['total_keys']} key-lines, {report['unique_keys']} unique keys"
    )
    if report["duplicate_keys"]:
        print(f"\nDUPLICATE KEYS ({len(report['duplicate_keys'])}):")
        for k, c in sorted(report["duplicate_keys"].items()):
            lines_for_key = report["duplicate_key_lines"][k]
            print(f"  {k} x{c} — lines {lines_for_key}")
    else:
        print("\nNo duplicate keys.")

    if report["inline_comment_lines"]:
        print(
            f"\nINLINE COMMENTS (move above value), "
            f"{len(report['inline_comment_lines'])} lines:"
        )
        print(f"  {report['inline_comment_lines']}")
    else:
        print("\nNo inline trailing comments found.")

    if args.duplicates_only:
        return 0

    print("\nKey-value shape counts:")
    shape_counts = Counter(e["shape"] for e in report["entries"] if e.get("kind") == "key")
    for shape, c in shape_counts.most_common():
        print(f"  {shape}: {c}")
    return 0


_REMOTE_MERGE_BODY = r"""
raw_bytes = remote_env.read_bytes()
raw = raw_bytes.decode("utf-8")
bom = "\ufeff" if raw.startswith("\ufeff") else ""
text = raw[len(bom):]
cut = sorted(set(wanted) & (cut_off_keys(text) | unsendable_keys(text, set(wanted))))
if cut:
    sys.exit("cannot read the whole remote value of " + ", ".join(cut) + "; remote file unchanged")
original = logical_lines(text, keepends=True)
seen = set()
out = []
eol = "\n"
for line in original:
    end = line[len(line.rstrip("\r\n")):]
    eol = end or eol
    s = line.strip()
    m = _ASSIGN.match(s) if s and not s.startswith("#") else None
    if m and m.group("key") in wanted:
        out.append(wanted[m.group("key")] + end)
        seen.add(m.group("key"))
    else:
        out.append(line)

missing = sorted(set(wanted) - seen)
if missing and out and continues(out[-1].rstrip("\r\n")):
    sys.exit("the remote file ends in a line continued by a backslash; remote file unchanged")
if missing and out and not out[-1].endswith(("\r", "\n")):
    out[-1] += eol
for k in missing:
    out.append(wanted[k] + eol)

new = (bom + "".join(out)).encode("utf-8")
if new == raw_bytes:
    # A line of its own, even after login output that ends in no line break.
    print()
    print("UNCHANGED: the remote file already holds these lines; nothing written")
    sys.exit(0)

backup = remote_env.with_name(remote_env.name + ".pre-push.bak")
exists = (
    "a push backup (.pre-push.bak) already exists beside the remote file; move it aside "
    "or re-run with --force; remote file unchanged"
)
if not force and os.path.lexists(backup):
    sys.exit(exists)
if "\n" in backup.name or "\r" in backup.name:
    sys.exit("the remote file name holds a line break; remote file unchanged")

st = os.stat(remote_env)
temps = []


def stage(data, mode):
    # A temp file beside the remote file, with its owner. It stays 0600 while it is filled,
    # and a failed chown aborts with the original untouched.
    fd, tmp = tempfile.mkstemp(dir=remote_env.parent, prefix=".envtk-", suffix=".tmp")
    temps.append(tmp)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(), 0o600)
        cur = os.fstat(f.fileno())
        if (cur.st_uid, cur.st_gid) != (st.st_uid, st.st_gid):
            os.fchown(f.fileno(), st.st_uid, st.st_gid)
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    return tmp


def sync_folder():
    dfd = os.open(remote_env.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


try:
    new_tmp = stage(new, stat.S_IMODE(st.st_mode))
    # Read it back: every pushed line must be there whole before anything is replaced.
    written = Path(new_tmp).read_bytes()
    held = {}
    for line in logical_lines(written.decode("utf-8", "replace")[len(bom):]):
        s = line.strip()
        m = _ASSIGN.match(s) if not s.startswith("#") else None
        if m and m.group("key") in wanted:
            held.setdefault(m.group("key"), set()).add(line)
    broken = sorted(k for k, v in wanted.items() if held.get(k) != {v})
    if broken or written != new:
        sys.exit("the new file does not hold every pushed line whole; remote file unchanged")

    # Ignore the backup before it exists.
    gitignore = remote_env.parent / ".gitignore"
    listed = gitignore.read_bytes() if gitignore.is_file() else b""
    entry = os.fsencode("/" + re.sub(r"([\\*?\[\] ])", r"\\\1", backup.name))
    if entry not in [line.strip() for line in listed.splitlines()]:
        with open(gitignore, "ab") as f:
            f.write(b"\n" if listed else b"")
            f.write(b"# env-toolkit: never commit a push backup\n" + entry + b"\n")

    old_tmp = stage(raw_bytes, 0o600)
    if Path(old_tmp).read_bytes() != raw_bytes:
        sys.exit("the backup could not be written whole; remote file unchanged")
    if force:
        os.replace(old_tmp, backup)
    else:
        try:
            os.link(old_tmp, backup)  # unlike a rename, never overwrites
        except FileExistsError:
            sys.exit(exists)
        except OSError:  # a file system without hard links
            os.replace(old_tmp, backup)
    sync_folder()
    os.replace(new_tmp, remote_env)
    sync_folder()
finally:
    for tmp in temps:
        if os.path.exists(tmp):
            os.unlink(tmp)

print("BACKUP: " + ascii(str(backup))[1:-1])
print("MERGED:" + ",".join(sorted(wanted)))
if missing:
    print("APPENDED (no prior line):" + ",".join(missing))
"""


def _remote_merge_script(remote_env: str, wanted: dict[str, str], force: bool = False) -> str:
    readers = "\n\n".join(
        inspect.getsource(f)
        for f in (
            core.split_lines,
            core.line_span,
            core.closing_quote,
            core.quote_ends_value,
            core.logical_lines,
            core.wrapped_tails,
            core.unreadable_lines,
            core.cut_off_keys,
            core.split_value,
            core.open_delimiter,
            core.shell_tokens,
            core.continues,
            core.leaves_open,
            core.clear_declaration,
            core.unsendable_keys,
        )
    )
    # ascii(): the script survives a remote host running under any locale.
    header = "\n".join(
        (
            "from __future__ import annotations",
            "",
            "import os, re, stat, sys, tempfile",
            "from pathlib import Path",
            "",
            f"remote_env = Path(os.path.realpath(os.path.expanduser({ascii(remote_env)})))",
            # key -> line; arrives on stdin, never written to a file of its own
            f"wanted = {ascii(wanted)}",
            f"force = {bool(force)}",
            f"_ASSIGN = re.compile({core._ASSIGN.pattern!r}, re.DOTALL)",
        )
    )
    return "\n\n".join((header, readers, _REMOTE_MERGE_BODY))


def _cmd_push(args: argparse.Namespace) -> int:
    # ssh reads an argument that starts with `-` as an option, and options can run commands.
    if not args.ssh_host or args.ssh_host.startswith("-"):
        return _refuse("--ssh-host must not be empty or start with '-'; nothing pushed")
    source = Path(args.local_env)
    if not source.is_file():
        print(f"ERROR: not found: {source}", file=sys.stderr)
        return 2

    keys = {k.strip() for k in args.keys.split(",") if k.strip()}
    if not keys:
        print("ERROR: no keys given", file=sys.stderr)
        return 2

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"env-toolkit push [{mode}]  {source} -> {args.ssh_host}:{args.remote_env}")

    # newline="": a carriage return inside a value is sent as it is.
    source_text = _read_utf8(source, newline="")
    if source_text is None:
        return 1
    cut = sorted(keys & (cut_off_keys(source_text) | core.unsendable_keys(source_text, keys)))
    if cut:
        print(
            f"ERROR: cannot read the whole value of {', '.join(cut)} in {source} "
            "(unclosed quote, unquoted multi-line value or PEM); nothing pushed. Quote the "
            "value, or check the lines around it.",
            file=sys.stderr,
        )
        return 1
    found = extract_keys(source_text, keys)
    missing_local = sorted(keys - found.keys())
    if missing_local:
        return _refuse(f"not found in {source}: {', '.join(missing_local)}; nothing pushed")
    print(f"  found {len(found)}: {', '.join(sorted(found))}")

    if not args.apply:
        print("\nDRY-RUN: nothing pushed. Re-run with --apply to push + merge.")
        return 0

    print(f"  merging into {args.remote_env} on {args.ssh_host}")
    snippet = _remote_merge_script(args.remote_env, found, args.force)
    ok, out, err = fsutil.ssh_run_python(args.ssh_host, snippet)
    # A menu or appliance shell echoes what it does not understand, values included.
    withheld = "(remote output withheld: it repeats part of a pushed value)"
    if not ok:
        if _echoes(err, found):
            err = withheld
        print(f"ERROR: remote merge failed: {err or 'ssh gave no error text'}", file=sys.stderr)
        return 1
    for out_line in out.strip().splitlines():
        print(f"  {withheld if _echoes(out_line, found) else out_line}")
    # ssh exits 0 for a host that only echoed, ignored or cut short the script.
    if not any(line.startswith(("MERGED:", "UNCHANGED:")) for line in out.splitlines()):
        return _refuse(
            "the remote host did not confirm the merge (no MERGED: or UNCHANGED: line); "
            "check the remote file"
        )
    return 0


def _echoes(remote_text: str, found: dict[str, str]) -> bool:
    """True if `remote_text` holds 6 characters in a row of a pushed value (all of a 4 or 5
    character one), as written or with the backslash escapes of repr() and ascii().

    Which characters get a backslash depends on the whole string that was escaped (the script
    holds the whole line), so both sides are also compared with every backslash removed."""
    bare_text = remote_text.replace("\\", "")
    for line in found.values():
        value = core.unquote(split_value(line.split("=", 1)[1])[0])
        for form in (value, ascii(value)[1:-1], repr(value)[1:-1]):
            for part, text in ((form, remote_text), (form.replace("\\", ""), bare_text)):
                size = min(len(part), 6)
                if size >= 4 and any(
                    part[i : i + size] in text for i in range(len(part) - size + 1)
                ):
                    return True
    return False


def _refuse(msg: str) -> int:
    print(f"ERROR: {msg}", file=sys.stderr)
    return 1


_UNSAFE_TEXT = re.compile(r"[\"'\\\r\n]|\s#")


def _unsafe(t: str) -> bool:
    return bool(
        _UNSAFE_TEXT.search(t) or "$" in t or t.startswith("#") or t != t.strip()
    )


def _fmt_owner(uid: int, gid: int) -> str:
    return f"{uid}:{gid}"


def _probe_write(path: Path, size: int) -> None:
    """Raise OSError where `size` bytes could not be written and renamed over `path`."""
    try:
        there = os.lstat(path)  # a name too long to rename to fails here
    except FileNotFoundError:
        there = None
    if there is not None:
        folder = os.stat(path.parent)
        if stat.S_ISDIR(there.st_mode):
            raise IsADirectoryError(errno.EISDIR, "is a directory", str(path))
        if folder.st_mode & stat.S_ISVTX and os.geteuid() not in (0, there.st_uid, folder.st_uid):
            raise PermissionError(errno.EPERM, "another user's file in a sticky folder", str(path))
    # Zeros, not the env: full disks and file size limits show without a second copy of a secret.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".envtk-", suffix=".tmp") as f:
        f.write(bytes(size))
        f.flush()


def _replace_blocked(
    env_path: Path, backup: Path, custom: tuple[str, ...], force: bool, size: int
) -> str | None:
    """Why `replace --apply` cannot write, found before anything is matched: a refusal that
    came after would tell that --from had matched. Writes only the .gitignore entries."""
    if backup.resolve() == env_path.resolve():
        return "--backup must differ from --env"
    if os.path.lexists(backup) and not force:
        return f"backup {backup} already exists; use --force to overwrite or move it aside"
    if "\n" in backup.name or "\r" in backup.name:
        return "--backup name holds a line break, so git cannot ignore it"
    try:
        fsutil.ensure_gitignore(backup.parent, apply=True, names=custom)
        _probe_write(backup, size)
    except OSError as exc:
        return f"cannot write backup {backup}: {exc.strerror}; {env_path} untouched"
    try:
        _probe_write(env_path, size)
    except OSError as exc:
        return f"cannot write {env_path}: {exc.strerror}; it is untouched"
    return None


def _print_counts(res: rp_mod.Result) -> None:
    for k in dict.fromkeys([*res.per_key, *res.ambiguous_per_key]):
        print(
            f"  {k}: {res.per_key.get(k, 0)} changed, "
            f"{res.ambiguous_per_key.get(k, 0)} skipped-ambiguous"
        )
    if res.comment_count or res.comment_ambiguous:
        print(
            f"  (comments): {res.comment_count} changed, "
            f"{res.comment_ambiguous} skipped-ambiguous"
        )
    print(f"total: {res.total} replacement(s) in {len(res.per_key)} key(s)")
    print(
        f"skipped-ambiguous: {res.ambiguous_total} match(es) of OLD.<label> in "
        f"{len(res.ambiguous_per_key)} key(s) left unchanged"
    )
    if res.skipped_unselected:
        print(f"skipped (not in --keys): {', '.join(res.skipped_unselected)}")
    if res.skipped_nomatch:
        print(f"skipped (no match): {', '.join(res.skipped_nomatch)}")


def _cmd_replace(args: argparse.Namespace) -> int:
    env_path = Path(args.env)
    old: str = args.old
    new: str = args.new
    if old == "" or new == "":
        return _refuse("--from and --to must be non-empty")
    if old == new:
        return _refuse("--from and --to are identical; nothing would change")
    try:
        for t in (old, new):
            t.encode()
    except UnicodeEncodeError:  # raised at the write, it would tell that --from had matched
        return _refuse("--from and --to must be valid UTF-8")
    if any(_unsafe(t) for t in (old, new)):
        return _refuse(
            "--from/--to must not contain a quote, backslash, CR/LF, '$', or whitespace "
            "followed by '#', and must not start with '#' or start/end with whitespace "
            "(would corrupt value structure)"
        )
    if os.path.islink(env_path):
        return _refuse(
            f"{env_path} is a symlink; replacing it would split link and target. "
            "Pass the real path."
        )
    if not env_path.is_file():
        return _refuse(f"not found: {env_path}")
    keys: set[str] | None = None
    if args.keys is not None:
        keys = {k.strip() for k in args.keys.split(",") if k.strip()}
        if not keys:
            return _refuse("--keys given but empty")

    try:
        orig = env_path.read_bytes()
        st = os.stat(env_path)
    except OSError as exc:
        return _refuse(f"cannot read {env_path}: {exc.strerror}")
    try:
        parsed = rp_mod.parse(orig)
    except rp_mod.Refusal as exc:
        return _refuse(f"{env_path}: {exc}")
    # Before any key is named: a "key" may be a piece of the value above it.
    if _report_unclear(env_path, core.unclear_lines(orig.decode("utf-8-sig"))):
        return 1
    dups = rp_mod.duplicate_keys(parsed)
    if dups:
        return _refuse(
            f"duplicate keys in {env_path}: {', '.join(dups)}. "
            "Dedupe the file first (see `env-toolkit report --duplicates-only`)."
        )
    if keys is not None:
        absent = sorted(keys - set(rp_mod.key_names(parsed)))
        if absent:
            return _refuse(f"--keys not present in file: {', '.join(absent)}")

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"env-toolkit replace [{mode}]  env={env_path}")
    if not args.apply:
        # Nothing here may depend on a value: match counts let repeated previews rebuild one.
        scope = [k for k in rp_mod.key_names(parsed) if keys is None or k in keys]
        print(f"keys in scope ({len(scope)}):")
        for k in scope:
            print(f"  {k}")
        if args.include_comments:
            print("  (comments)")
        print("DRY-RUN: nothing written. Counts are shown by --apply, which writes.")
        return 0

    default_bak = env_path.with_name(env_path.name + ".pre-replace.bak")
    backup = Path(args.backup) if args.backup else default_bak
    custom = (backup.name,) if args.backup else ()
    # Upper bound of the new file: every byte of the old one replaced, capped at 16 MiB.
    size = max(len(orig), min(len(orig) * len(new.encode()), 1 << 24))
    why = _replace_blocked(env_path, backup, custom, args.force, size)
    if why:
        return _refuse(why)

    res = rp_mod.transform(parsed, old, new, keys, args.include_comments, args.word_boundary)
    # Pre-write, in-memory verification: a bad result is refused before ANY write.
    probs = verifier.verify(
        orig, res.new_bytes, old, new, keys, args.include_comments, args.word_boundary
    )
    if probs:
        print(
            f"ERROR: pre-write verification FAILED ({len(probs)} problem(s)); "
            "refused, nothing written (no backup).",
            file=sys.stderr,
        )
        for pr in probs[:20]:
            print(f"  - {pr}", file=sys.stderr)
        return 1

    if res.total == 0:
        # Ambiguous matches are not counted here: nothing is written, so a count would
        # tell which --from matched, as often as it is asked.
        print("nothing to do: no replaceable matches; file untouched.")
        return 0

    owner = (st.st_uid, st.st_gid)
    warns: list[str] = []
    try:
        w = fsutil.write_secure_bytes(backup, orig, owner)
    except OSError as exc:
        return _refuse(f"cannot write backup {backup}: {exc.strerror}; {env_path} untouched")
    if w:
        print(
            f"WARNING: ownership mismatch, backup: {w}. Fix with chown.", file=sys.stderr
        )
    print(f"backed up -> {backup} (0600, owner {_fmt_owner(*owner)} requested)")
    try:
        w = fsutil.write_secure_bytes(env_path, res.new_bytes, owner)
    except OSError as exc:
        print(
            f"ERROR: write of {env_path} failed ({exc.strerror}); original is at {backup}.",
            file=sys.stderr,
        )
        return 3
    _print_counts(res)  # only now: a count with nothing written is a free guess at a value
    if w:
        warns.append(f"env: {w}")
    for x in warns:
        print(f"WARNING: ownership mismatch, {x}. Fix with chown; backup mode/owner as noted "
              f"above.", file=sys.stderr)
    nst = os.stat(env_path)
    print(
        f"mode/owner: was {stat.S_IMODE(st.st_mode):04o} {_fmt_owner(*owner)} -> "
        f"now {stat.S_IMODE(nst.st_mode):04o} {_fmt_owner(nst.st_uid, nst.st_gid)}"
    )
    probs = verifier.verify(
        orig, env_path.read_bytes(), old, new, keys, args.include_comments, args.word_boundary
    )
    if probs:
        print(
            f"ERROR: post-write verification FAILED ({len(probs)} problem(s)); nothing was "
            f"restored. Original is at {backup}; inspect {env_path} before use.",
            file=sys.stderr,
        )
        for pr in probs[:20]:
            print(f"  - {pr}", file=sys.stderr)
        return 3
    print(f"wrote {env_path}; verified: only targeted values changed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return _run(args)
    except OSError as exc:
        return _refuse(f"{exc.strerror}: {exc.filename}")


def _run(args: argparse.Namespace) -> int:
    if args.command == "migrate":
        return _cmd_migrate(args)
    if args.command == "diff":
        return _cmd_diff(args)
    if args.command == "reorg":
        return _cmd_reorg(args)
    if args.command == "report":
        return _cmd_report(args)
    if args.command == "push":
        return _cmd_push(args)
    if args.command == "replace":
        return _cmd_replace(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

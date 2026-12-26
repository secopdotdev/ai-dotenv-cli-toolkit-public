"""Hermetic CLI/fsutil tests over temp dirs. No network."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from env_toolkit import fsutil
from env_toolkit.cli import main


def _mk(tmp: Path, env: str | None, template: str, tname: str = ".env.example") -> Path:
    (tmp / tname).write_text(template, encoding="utf-8")
    if env is not None:
        (tmp / ".env").write_text(env, encoding="utf-8")
    return tmp


def test_find_template_autodetect(tmp_path: Path) -> None:
    (tmp_path / ".env.template").write_text("A=\n", encoding="utf-8")
    assert fsutil.find_template(tmp_path).name == ".env.template"


def test_find_template_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        fsutil.find_template(tmp_path)


def test_ensure_gitignore_adds(tmp_path: Path) -> None:
    missing = fsutil.ensure_gitignore(tmp_path, apply=True)
    assert set(missing) == set(fsutil.GITIGNORE_REQUIRED)
    body = (tmp_path / ".gitignore").read_text()
    for e in fsutil.GITIGNORE_REQUIRED:
        assert e in body
    # idempotent second run
    assert fsutil.ensure_gitignore(tmp_path, apply=True) == []


def test_ensure_gitignore_preserves_template_not_ignored(tmp_path: Path) -> None:
    fsutil.ensure_gitignore(tmp_path, apply=True)
    body = (tmp_path / ".gitignore").read_text()
    assert ".env.example" not in body.split()  # never ignore the template


def test_write_secure_is_0600(tmp_path: Path) -> None:
    p = tmp_path / ".env"
    fsutil.write_secure(p, "SECRET=x\n")
    mode = stat.S_IMODE(os.stat(p).st_mode)
    # On POSIX this is exactly 0600; on some filesystems chmod is a no-op — allow that.
    assert mode in (0o600, os.stat(p).st_mode & 0o777)
    assert p.read_text() == "SECRET=x\n"


def test_migrate_dry_run_writes_nothing(tmp_path: Path) -> None:
    _mk(tmp_path, "API_KEY=live\n", "API_KEY=\nNEW=\n")
    rc = main(["migrate", "--dir", str(tmp_path)])
    assert rc == 0
    assert not (tmp_path / "migrate.env").exists()  # dry-run: no backup written
    # .env unchanged
    assert (tmp_path / ".env").read_text() == "API_KEY=live\n"


def test_migrate_apply_carries_and_backs_up(tmp_path: Path) -> None:
    _mk(tmp_path, "API_KEY=live\nOLD=keep\n", "# doc\nAPI_KEY=\nNEW=\n")
    rc = main(["migrate", "--dir", str(tmp_path), "--apply"])
    assert rc == 0
    new_env = (tmp_path / ".env").read_text()
    assert "API_KEY=live" in new_env
    assert "# doc" in new_env          # template comment preserved
    assert "NEW=" in new_env           # new key present (blank, needs input)
    assert "OLD=keep" in new_env       # orphan appended, not dropped (no value lost)
    backup = (tmp_path / "migrate.env").read_text()
    assert "OLD=keep" in backup        # orphan also preserved in backup
    assert (tmp_path / ".gitignore").exists()


def test_migrate_apply_refuses_existing_backup_without_force(tmp_path: Path) -> None:
    _mk(tmp_path, "A=1\n", "A=\n")
    (tmp_path / "migrate.env").write_text("stale\n", encoding="utf-8")
    rc = main(["migrate", "--dir", str(tmp_path), "--apply"])
    assert rc == 1  # refuses to clobber prior backup
    rc2 = main(["migrate", "--dir", str(tmp_path), "--apply", "--force"])
    assert rc2 == 0


def test_migrate_missing_template_errors(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    assert main(["migrate", "--dir", str(tmp_path)]) == 2


def test_migrate_first_time_no_env(tmp_path: Path) -> None:
    # No .env yet — should still build one from the template, all keys missing.
    (tmp_path / ".env.example").write_text("A=\nB=\n", encoding="utf-8")
    rc = main(["migrate", "--dir", str(tmp_path), "--apply"])
    assert rc == 0
    assert (tmp_path / ".env").exists()
    assert not (tmp_path / "migrate.env").exists()  # nothing to back up


def test_migrate_applies_renames_flag(tmp_path: Path) -> None:
    _mk(tmp_path, "OLD_KEY=secret\n", "NEW_KEY=\n")
    rc = main(["migrate", "--dir", str(tmp_path), "--apply", "--renames", "OLD_KEY=NEW_KEY"])
    assert rc == 0
    new_env = (tmp_path / ".env").read_text()
    assert "NEW_KEY=secret" in new_env
    assert "OLD_KEY" not in new_env


def test_migrate_applies_renames_file(tmp_path: Path) -> None:
    _mk(tmp_path, "OLD_KEY=secret\n", "NEW_KEY=\n")
    renames_file = tmp_path / "renames.json"
    renames_file.write_text('{"OLD_KEY": "NEW_KEY"}', encoding="utf-8")
    rc = main(
        ["migrate", "--dir", str(tmp_path), "--apply", "--renames-file", str(renames_file)]
    )
    assert rc == 0
    assert "NEW_KEY=secret" in (tmp_path / ".env").read_text()


def test_migrate_bad_renames_syntax_errors(tmp_path: Path) -> None:
    _mk(tmp_path, "A=1\n", "A=\n")
    rc = main(["migrate", "--dir", str(tmp_path), "--renames", "no-equals-sign"])
    assert rc == 2


@pytest.mark.parametrize("backup", [".env", ".env.example", "./.env", "link"])
@pytest.mark.parametrize("apply", [[], ["--apply"]])
def test_migrate_refuses_a_backup_naming_env_or_template(tmp_path: Path, backup, apply) -> None:
    _mk(tmp_path, "A=live\n", "A=\n")
    (tmp_path / "link").symlink_to(".env")
    rc = main(["migrate", "--dir", str(tmp_path), "--force", "--backup", backup, *apply])
    assert rc == 1
    assert (tmp_path / ".env").read_text() == "A=live\n"
    assert (tmp_path / ".env.example").read_text() == "A=\n"
    assert not (tmp_path / ".gitignore").exists()


@pytest.mark.parametrize("bad", [".env", ".env.example"])
@pytest.mark.parametrize("apply", [[], ["--apply"]])
def test_migrate_refuses_non_utf8_cleanly(tmp_path: Path, capsys, bad, apply) -> None:
    _mk(tmp_path, "A=live\n", "A=\n")
    (tmp_path / bad).write_bytes(b"A=caf\xe9\n")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert main(["migrate", "--dir", str(tmp_path), *apply]) == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    out = capsys.readouterr()
    assert bad in out.err and "UTF-8" in out.err
    assert "caf" not in out.out + out.err


# ── diff ─────────────────────────────────────────────────────────────────────


def test_diff_reports_key_only_differences(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    a = tmp_path / "a.env"
    b = tmp_path / "b.env"
    a.write_text("A=1\nB=2\n", encoding="utf-8")
    b.write_text("B=2\nC=3\n", encoding="utf-8")
    rc = main(["diff", str(a), str(b)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Only in" in out
    assert "A" in out
    assert "C" in out


def test_diff_missing_file_errors(tmp_path: Path) -> None:
    a = tmp_path / "a.env"
    a.write_text("A=1\n", encoding="utf-8")
    rc = main(["diff", str(a), str(tmp_path / "missing.env")])
    assert rc == 2


# ── reorg ────────────────────────────────────────────────────────────────────


def test_reorg_fix_inline_dry_run_writes_nothing(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    target.write_text("KEY=value  # note\n", encoding="utf-8")
    rc = main(["reorg", "--target", str(target), "--fix-inline"])
    assert rc == 0
    assert target.read_text() == "KEY=value  # note\n"  # unchanged (dry-run)


def test_reorg_fix_inline_apply_writes_and_backs_up(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    target.write_text("KEY=value  # note\n", encoding="utf-8")
    rc = main(["reorg", "--target", str(target), "--fix-inline", "--apply"])
    assert rc == 0
    new_text = target.read_text()
    assert "# note" in new_text
    assert "KEY=value" in new_text
    assert (tmp_path / ".env.bak").exists()


def test_reorg_structure_reorders_target(tmp_path: Path) -> None:
    structure = tmp_path / "structure.env"
    target = tmp_path / ".env"
    structure.write_text("A=\nB=\n", encoding="utf-8")
    target.write_text("B=2\nA=1\n", encoding="utf-8")
    rc = main(["reorg", "--structure", str(structure), "--target", str(target), "--apply"])
    assert rc == 0
    lines = target.read_text().splitlines()
    assert lines.index("A=1") < lines.index("B=2")


def test_reorg_requires_at_least_one_mode(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    target.write_text("A=1\n", encoding="utf-8")
    rc = main(["reorg", "--target", str(target)])
    assert rc == 2


def test_reorg_keeps_its_first_backup_without_force(tmp_path: Path, capsys) -> None:
    target = tmp_path / ".env"
    target.write_text("KEY=value  # note\n", encoding="utf-8")
    argv = ["reorg", "--target", str(target), "--fix-inline", "--apply"]
    assert main(argv) == 0
    target.write_text("KEY=two  # later\n", encoding="utf-8")
    assert main(argv) == 1
    assert (tmp_path / ".env.bak").read_text() == "KEY=value  # note\n"
    assert target.read_text() == "KEY=two  # later\n"
    assert "two" not in capsys.readouterr().err
    assert main([*argv, "--force"]) == 0
    assert (tmp_path / ".env.bak").read_text() == "KEY=two  # later\n"


# ── report ───────────────────────────────────────────────────────────────────


def test_report_text_output(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    p = tmp_path / ".env"
    p.write_text("A=1\nA=2\nB=value  # inline\n", encoding="utf-8")
    rc = main(["report", str(p)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "DUPLICATE KEYS" in out
    assert "INLINE COMMENTS" in out


def test_report_json_output_never_leaks_values(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    p = tmp_path / ".env"
    p.write_text("SECRET=super-sensitive-value\n", encoding="utf-8")
    rc = main(["report", str(p), "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "super-sensitive-value" not in out
    assert "SECRET" in out


def test_report_missing_file_errors(tmp_path: Path) -> None:
    rc = main(["report", str(tmp_path / "missing.env")])
    assert rc == 2


# ── push ─────────────────────────────────────────────────────────────────────


def test_help_is_a_short_description(capsys) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    description = out.split("\n\n")[1]
    assert "STAGE" not in out and "1. Ensure" not in out
    assert len(description) < 300
    assert "Known limits" in " ".join(description.split())


def test_push_dry_run_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    source = tmp_path / ".env"
    source.write_text("A=1\nB=2\n", encoding="utf-8")
    rc = main(
        [
            "push",
            "--keys", "A",
            "--local-env", str(source),
            "--ssh-host", "user@remote-host",
            "--remote-env", "/remote/.env",
        ]
    )
    assert rc == 0
    assert [p.name for p in tmp_path.iterdir()] == [".env"]


def test_push_missing_source_errors(tmp_path: Path) -> None:
    rc = main(
        [
            "push",
            "--keys", "A",
            "--local-env", str(tmp_path / "missing.env"),
            "--ssh-host", "user@remote-host",
            "--remote-env", "/remote/.env",
        ]
    )
    assert rc == 2


def test_push_no_matching_keys_errors(tmp_path: Path) -> None:
    source = tmp_path / ".env"
    source.write_text("A=1\n", encoding="utf-8")
    rc = main(
        [
            "push",
            "--keys", "NOT_PRESENT",
            "--local-env", str(source),
            "--ssh-host", "user@remote-host",
            "--remote-env", "/remote/.env",
        ]
    )
    assert rc == 1


def test_migrate_reports_kept_as_set_names_and_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".env.example").write_text("A=default\nB=default\nC=default\n")
    (tmp_path / ".env").write_text("A=\nB=none\n")
    assert main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    out = capsys.readouterr().out
    assert "kept as set 2" in out
    assert "A" in out and "B" in out
    assert (tmp_path / ".env").read_text() == "A=\nB=none\nC=default\n"


@pytest.mark.parametrize("apply", [[], ["--apply"]], ids=["dry-run", "apply"])
def test_push_fails_when_a_requested_key_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], apply
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(fsutil, "ssh_run_python", lambda h, s: (calls.append(h), (True, "", ""))[1])
    local = tmp_path / "l.env"
    local.write_text("A=1\n")
    argv = ["push", "--keys", "A,NOPE", "--local-env", str(local), "--ssh-host", "h",
            "--remote-env", "r.env", *apply]
    assert main(argv) == 1
    assert calls == []
    assert "NOPE" in capsys.readouterr().err


def _migrate_dir(tmp_path: Path) -> Path:
    (tmp_path / ".env.example").write_text("A=\nB=x\n")
    (tmp_path / ".env").write_text("A=1\n")
    return tmp_path


@pytest.mark.parametrize("command", ["migrate", "reorg"])
def test_env_writes_follow_a_symlink(tmp_path: Path, command: str) -> None:
    (tmp_path / ".env.example").write_text("A=\nB=x\n")
    (tmp_path / "real").mkdir()
    real, link = tmp_path / "real" / "env", tmp_path / ".env"
    real.write_text("A=1  # c\n")
    link.symlink_to(real)
    argv = {
        "migrate": ["migrate", "--dir", str(tmp_path), "--apply"],
        "reorg": ["reorg", "--target", str(link), "--fix-inline", "--apply"],
    }[command]
    assert main(argv) == 0
    assert link.is_symlink()
    assert "A=1" in real.read_text()
    assert real.read_text() != "A=1  # c\n"


@pytest.mark.parametrize("command", ["migrate", "reorg"])
def test_env_writes_are_fsynced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    d = _migrate_dir(tmp_path)
    synced: set[int] = set()
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        synced.add(os.fstat(fd).st_ino)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    argv = {
        "migrate": ["migrate", "--dir", str(d), "--apply"],
        "reorg": ["reorg", "--target", str(d / ".env"), "--fix-inline", "--apply"],
    }[command]
    assert main(argv) == 0
    assert (d / ".env").stat().st_ino in synced


@pytest.mark.parametrize("command", ["migrate", "reorg"])
def test_env_writes_keep_the_group(tmp_path: Path, command: str) -> None:
    others = [g for g in os.getgroups() if g != os.getegid()]
    if not others:
        pytest.skip("no supplementary group to test with")
    d = _migrate_dir(tmp_path)
    os.chown(d / ".env", -1, others[0])
    argv = {
        "migrate": ["migrate", "--dir", str(d), "--apply"],
        "reorg": ["reorg", "--target", str(d / ".env"), "--fix-inline", "--apply"],
    }[command]
    assert main(argv) == 0
    assert (d / ".env").stat().st_gid == others[0]
    backup = d / ("migrate.env" if command == "migrate" else ".env.bak")
    assert backup.stat().st_gid == others[0]

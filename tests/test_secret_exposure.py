"""Secret-bearing files are ignored by git, and `push` keeps the remote file's mode and owner.

`push` runs for real here: ssh is stubbed and the remote script runs in a local python3.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from env_toolkit import cli, fsutil
from env_toolkit.core import keys_of

SECRET = "s3cret-value"  # noqa: S105 (dummy)


@pytest.fixture(params=[0o077, 0o000], ids=["strict-umask", "loose-umask"])
def umask(request):
    old = os.umask(request.param)
    yield request.param
    os.umask(old)


@pytest.fixture
def local_ssh(monkeypatch):
    def run_python(ssh_host, script):
        r = subprocess.run([sys.executable, "-"], input=script, capture_output=True, text=True)
        return r.returncode == 0, r.stdout, r.stderr

    monkeypatch.setattr(fsutil, "ssh_run_python", run_python)


def _push(tmp_path: Path, remote: Path, local_text: str, keys: str = "A") -> int:
    local = tmp_path / "local.env"
    local.write_text(local_text)
    return cli.main([
        "push", "--keys", keys, "--local-env", str(local), "--ssh-host", "h",
        "--remote-env", str(remote), "--apply",
    ])


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_push_keeps_remote_mode(tmp_path, local_ssh, umask, mode):
    remote = tmp_path / "remote.env"
    remote.write_text("A=old\nB=2\n")
    remote.chmod(mode)
    assert _push(tmp_path, remote, f"A={SECRET}\n") == 0
    assert remote.read_text() == f"A={SECRET}\nB=2\n"
    assert stat.S_IMODE(remote.stat().st_mode) == mode
    assert list(tmp_path.glob(".envtk-*")) == []


def test_push_keeps_remote_group(tmp_path, local_ssh):
    others = [g for g in os.getgroups() if g != os.getegid()]
    if not others:
        pytest.skip("no supplementary group to test with")
    remote = tmp_path / "remote.env"
    remote.write_text("A=old\n")
    os.chown(remote, -1, others[0])
    assert _push(tmp_path, remote, f"A={SECRET}\n") == 0
    assert remote.stat().st_gid == others[0]


def test_temp_file_is_0600_before_content(tmp_path, local_ssh, umask):
    """The mode is fixed on the open descriptor before the first byte is written."""
    remote = tmp_path / "remote.env"
    remote.write_text("A=old\n")
    script = cli._remote_merge_script(str(remote), {"A": "A=1"})
    fixed = script.index("os.fchmod(f.fileno(), 0o600)")
    assert script.index("mkstemp(") < fixed < script.index("f.write(")


def _git_init(directory: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=directory, check=True)  # noqa: S607


def _ignored(directory: Path, name: str) -> bool:
    argv = ["git", "check-ignore", "-q", name]
    return subprocess.run(argv, cwd=directory).returncode == 0  # noqa: S603


def test_replace_backup_is_ignored(tmp_path):
    _git_init(tmp_path)
    env = tmp_path / ".env"
    env.write_text("HOST=old\n")
    assert cli.main(["replace", "--env", str(env), "--from", "old", "--to", "new", "--apply"]) == 0
    assert (tmp_path / ".env.pre-replace.bak").exists()
    assert _ignored(tmp_path, ".env.pre-replace.bak")


@pytest.fixture
def stub_path(tmp_path, monkeypatch):
    """Stand-in `ssh` and `scp` on PATH: each logs its argv; ssh runs stdin in a local python3."""
    bin_dir, log = tmp_path / "bin", tmp_path / "argv.log"
    bin_dir.mkdir()
    for name in ("ssh", "scp"):
        body = f"#!{sys.executable}\nimport subprocess, sys\n"
        body += f"open({str(log)!r}, 'a').write(' '.join(['{name}', *sys.argv[1:]]) + '\\n')\n"
        if name == "ssh":
            body += "if sys.argv[2:] == ['python3', '-']:\n"
            run = f"subprocess.run([{sys.executable!r}, '-'], input=sys.stdin.buffer.read())"
            body += f"    sys.exit({run}.returncode)\n"
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


@pytest.mark.parametrize("remote_exists", [True, False], ids=["merged", "merge-fails"])
def test_push_sends_lines_over_stdin_only(tmp_path, monkeypatch, capsys, stub_path, remote_exists):
    work, far = tmp_path / "work", tmp_path / "far"
    work.mkdir()
    far.mkdir()
    monkeypatch.chdir(work)
    Path("local.env").write_text(f"A={SECRET}\n")
    if remote_exists:
        (far / "r.env").write_text("A=old\n")
    rc = cli.main(["push", "--keys", "A", "--local-env", "local.env", "--ssh-host", "h",
                   "--remote-env", str(far / "r.env"), "--apply"])
    assert rc == (0 if remote_exists else 1)
    assert stub_path.read_text().splitlines() == ["ssh h python3 -"]
    assert [p.name for p in work.iterdir()] == ["local.env"]
    # A merge also leaves the backup and its ignore entry.
    merged = [".gitignore", "r.env", "r.env.pre-push.bak"]
    assert sorted(p.name for p in far.iterdir()) == (merged if remote_exists else [])
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err
    if remote_exists:
        assert (far / "r.env").read_text() == f"A={SECRET}\n"


@pytest.mark.parametrize("name", ["mybak", "sub/old secrets[1].txt", "#bak", "!bak"])
def test_custom_replace_backup_is_ignored(tmp_path, name):
    _git_init(tmp_path)
    (tmp_path / "sub").mkdir()
    env = tmp_path / ".env"
    env.write_text("HOST=old\n")
    argv = ["replace", "--env", str(env), "--from", "old", "--to", "new",
            "--backup", str(tmp_path / name), "--apply"]
    assert cli.main(argv) == 0
    assert (tmp_path / name).exists()
    assert _ignored(tmp_path, name)


@pytest.mark.parametrize(
    "name",
    [".env.pre-replace.bak", ".env.production.bak", ".envtk-abc.tmp", ".scratch/run/state.json"],
)
def test_repo_gitignore_covers(tmp_path, name):
    # Check a copy of the file, so the test also runs where the source tree has no .git.
    root = Path(__file__).resolve().parent.parent
    _git_init(tmp_path)
    (tmp_path / ".gitignore").write_bytes((root / ".gitignore").read_bytes())
    assert _ignored(tmp_path, name)


BODY = ["ZmFrZWJvZHkx", "ZmFrZWJvZHky="]
PEMS = {
    "closed": "K=-----BEGIN X-----\n{0}=\n{1}\n-----END X-----\nNEXT=1\n",
    "no-end": "K=-----BEGIN X-----\n{0}=\n{1}\n",
    "unclosed-quote": 'K="-----BEGIN X-----\n{0}=\n{1}\n-----END X-----\nNEXT=1\n',
    "header-on-own-line": "K=\n-----BEGIN X-----\n{0}=\n{1}\n-----END X-----\nNEXT=1\n",
}


@pytest.mark.parametrize("argv", [["diff"], ["report"], ["report", "--json"]], ids=" ".join)
@pytest.mark.parametrize("shape", PEMS)
def test_unquoted_pem_body_is_never_a_key_name(tmp_path, capsys, argv, shape):
    env, other = tmp_path / "t.env", tmp_path / "o.env"
    # Twice, so the plain report would list a body line as a duplicate key.
    env.write_text(PEMS[shape].format(*BODY) * 2)
    other.write_text("")
    assert cli.main([*argv, str(env), *([str(other)] if argv == ["diff"] else [])]) == 0
    out = capsys.readouterr().out
    assert "ZmFrZWJvZHk" not in out
    assert "K" in out
    if "NEXT" in PEMS[shape] and argv != ["report"]:
        assert "NEXT" in out


@pytest.mark.parametrize("argv", [["diff"], ["report", "--json"]], ids=" ".join)
def test_diff_and_report_see_the_first_key_of_a_bom_file(tmp_path, capsys, argv):
    env, other = tmp_path / "t.env", tmp_path / "o.env"
    env.write_bytes(b"\xef\xbb\xbfFIRST=1\n")
    other.write_text("")
    assert cli.main([*argv, str(env), *([str(other)] if argv == ["diff"] else [])]) == 0
    assert "FIRST" in capsys.readouterr().out


def test_keys_after_an_unfilled_pem_placeholder_are_still_listed():
    text = "K=-----BEGIN PRIVATE KEY-----...\nEMPTY=\nHOST=h\n"
    assert keys_of(text) == {"K", "EMPTY", "HOST"}


@pytest.mark.parametrize("name", ["old.env", "sub/old.env", "#saved"])
def test_custom_migrate_backup_is_ignored(tmp_path, name):
    _git_init(tmp_path)
    (tmp_path / "sub").mkdir()
    (tmp_path / ".env").write_text("A=1\n")
    (tmp_path / ".env.example").write_text("A=\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--backup", name, "--apply"]) == 0
    assert (tmp_path / name).exists()
    assert _ignored(tmp_path, name)


@pytest.mark.parametrize("name", ["envfile", "env.production", "prod.env.local"])
def test_reorg_backup_of_any_name_is_ignored(tmp_path, name):
    _git_init(tmp_path)
    (tmp_path / name).write_text("A=1  # c\n")
    assert cli.main(["reorg", "--target", str(tmp_path / name), "--fix-inline", "--apply"]) == 0
    assert (tmp_path / f"{name}.bak").exists()
    assert _ignored(tmp_path, f"{name}.bak")


def test_push_remote_tilde_path_reaches_the_remote_home(tmp_path, local_ssh, monkeypatch):
    home = tmp_path / "remote-home"
    (home / "x").mkdir(parents=True)
    (home / "x" / ".env").write_text("A=old\n")
    monkeypatch.setenv("HOME", str(home))
    assert _push(tmp_path, Path("~/x/.env"), f"A={SECRET}\n") == 0
    assert (home / "x" / ".env").read_text() == f"A={SECRET}\n"


# ── documented claims ───────────────────────────────────────────────────────


def _project(tmp_path: Path) -> Path:
    """A git repo with a template and a live env whose every value is a marker."""
    _git_init(tmp_path)
    (tmp_path / ".env.example").write_text("# token\nTOKEN=\n\n# new\nNEEDED=\nHOST=localhost\n")
    env = tmp_path / ".env"
    env.write_text(
        f"TOKEN={SECRET}-a  # note\nOLD={SECRET}-b\nDUP={SECRET}-c\nDUP={SECRET}-d\n"
        f"HOST={SECRET}-e\n"
    )
    env.chmod(0o644)
    return env


def test_migrate_ignores_the_env_and_its_backup(tmp_path):
    _project(tmp_path)
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    assert _ignored(tmp_path, ".env")
    assert _ignored(tmp_path, "migrate.env")
    assert not _ignored(tmp_path, ".env.example")


@pytest.mark.parametrize("command", ["migrate", "reorg", "replace"])
def test_written_files_and_backups_are_0600(tmp_path, umask, command):
    env = _project(tmp_path)
    if command == "replace":
        env.write_text(f"TOKEN={SECRET}\n")
    argv, backup = {
        "migrate": (["migrate", "--dir", str(tmp_path)], "migrate.env"),
        "reorg": (["reorg", "--target", str(env), "--fix-inline"], ".env.bak"),
        "replace": (
            ["replace", "--env", str(env), "--from", "value", "--to", "other",
             "--no-word-boundary"],
            ".env.pre-replace.bak",
        ),
    }[command]
    assert cli.main([*argv, "--apply"]) == 0
    for path in (env, tmp_path / backup):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name


@pytest.mark.parametrize(
    "command",
    [
        "migrate", "migrate --apply", "diff ENV EXAMPLE", "report ENV", "report --json ENV",
        "report --duplicates-only ENV", "reorg --fix-inline --structure EXAMPLE",
        "reorg --fix-inline --structure EXAMPLE --apply", "push", "push --apply",
        "replace", "replace --apply",
    ],
)
def test_no_command_prints_a_value(tmp_path, capsys, local_ssh, command: str):
    env = _project(tmp_path)
    example, remote = tmp_path / ".env.example", tmp_path / "remote.env"
    remote.write_text(f"TOKEN={SECRET}-remote\n")
    name, *rest = command.split()
    rest = [{"ENV": str(env), "EXAMPLE": str(example)}.get(a, a) for a in rest]
    if name == "migrate":
        rest += ["--dir", str(tmp_path)]
    elif name == "reorg":
        rest += ["--target", str(env)]
    elif name == "push":
        rest += ["--keys", "TOKEN,OLD", "--local-env", str(env), "--ssh-host", "h",
                 "--remote-env", str(remote)]
    elif name == "replace":
        env.write_text(f"TOKEN={SECRET}-a\nHOST={SECRET}-e\n")
        rest += ["--env", str(env), "--from", "value", "--to", "other", "--no-word-boundary"]
    assert cli.main([name, *rest]) == 0
    out = capsys.readouterr()
    assert out.out
    assert "s3cret" not in out.out + out.err


def test_push_appends_a_key_the_remote_does_not_have(tmp_path, local_ssh, capsys):
    remote = tmp_path / "remote.env"
    remote.write_text("B=2")
    assert _push(tmp_path, remote, f"A={SECRET}\n") == 0
    assert remote.read_text() == f"B=2\nA={SECRET}\n"
    assert "APPENDED (no prior line):A" in capsys.readouterr().out


def test_report_duplicates_only_lists_them_and_stops(tmp_path, capsys):
    env = tmp_path / "t.env"
    env.write_text("A=1\nA=2\nB=3\n")
    assert cli.main(["report", "--duplicates-only", str(env)]) == 0
    out = capsys.readouterr().out
    assert "DUPLICATE KEYS (1)" in out
    assert "A x2" in out
    assert "shape counts" not in out

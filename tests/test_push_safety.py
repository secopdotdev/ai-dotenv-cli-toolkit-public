"""Paths that could leak or lose a value. Fake values only.

The real CLI runs in a child process with an `ssh` stand-in on PATH; the remote script runs here.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from env_toolkit import cli, fsutil

SRC = Path(__file__).resolve().parent.parent / "src"
TAIL = "FAKEtail"  # the piece of a secret that must never be printed or cut
W64 = "Qx7" * 21 + "Q"  # 64 dummy base64 characters, mixed case


@pytest.fixture
def run(tmp_path):
    """Run the CLI in a child process; `ssh` logs its arguments and runs the command here."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ssh = bin_dir / "ssh"
    ssh.write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path}/ssh.log"\nshift\nexec "$@"\n')
    ssh.chmod(0o755)
    path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    env = {**os.environ, "PYTHONPATH": str(SRC), "PATH": path}

    def _run(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [sys.executable, "-m", "env_toolkit", *argv],
            capture_output=True, text=True, env=env, cwd=tmp_path,
        )

    return _run


def _push(run, tmp_path: Path, local: str | bytes, remote: str | bytes, *extra: str, keys="K"):
    lp, rp = tmp_path / "local.env", tmp_path / "far" / "remote.env"
    rp.parent.mkdir(exist_ok=True)
    lp.write_bytes(local.encode() if isinstance(local, str) else local)
    rp.write_bytes(remote.encode() if isinstance(remote, str) else remote)
    r = run("push", "--keys", keys, "--local-env", str(lp), "--ssh-host", "h",
            "--remote-env", str(rp), "--apply", *extra)
    return r, rp


def _bak(remote: Path) -> Path:
    return remote.with_name(remote.name + ".pre-push.bak")


def _tree(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


# ── push sends the whole value or fails ────────────────────────────────────

CUT = {
    "tail=": f"K=FAKEfirstLineABCdef0123456789abcd\n{TAIL}Xy12=\n",
    "upper-tail=": "K=FAKEfirst\nFAKETAIL12=\n",
    "tail=text": f"K=FAKEfirst\n{TAIL}=more\n",
    "tail==text": f"K=FAKEfirst\n{TAIL}==more\n",
    "tail==": f"K=Basic FAKE.abc\n{TAIL}==\n",
    "lower-tail=": "K=FAKEfirst\nfaketail=\n",
    "hash": f"K=FAKEfirst\n#{TAIL}\n",
    "hash-lower-name": "K=FAKEfirst\n#faketail=\n",
    "base64-64": f"K={W64}\n{TAIL}a=\n",
    "base64-bare": f"K={W64}\n{W64}\n",
    "blank-between": f"K=FAKEfirst\n\n{TAIL}=\n",
    "upper-after-blank": "K=FAKEfirst\n\nFAKETAIL==\n",
    "comment-between": f"K=FAKEfirst\n# note\n{TAIL}=\n",
    "middle-blank-name": f"K=FAKEfirst\nname=\n{TAIL}=x\n",
    "comment-then-bare": "K=FAKEfirst\n# note\nFAKEbare\n",
    "bare-cr": f"K=FAKEfirst\r{TAIL}=\r",
    "empty-first": f"K=\n{TAIL}=\n",
    "no-begin": "K=\nFAKEbody\n-----END X-----\n",
    "glued-quote": f'K="a"b\n{TAIL}=\n',
    "triple-quote": 'K="""\nfake=body\n"""\n',
    "triple-single": "K='''\nfake=body\n'''\n",
    "backtick": "K=`FAKEfirst\nfake=body`\n",
    "header-dots": "K=-----BEGIN X-----...\nFAKEbody\n-----END X-----\n",
    "header-only": "K=-----BEGIN PRIVATE\x20KEY-----...\n",
    "header-note": "K=-----BEGIN X----- # note\n",
    "header-inside": "K=FAKE -----BEGIN X-----\n",
    "ssh2": "K=---- BEGIN SSH2 PUBLIC KEY ----\nFAKEbody=\n---- END SSH2 PUBLIC KEY ----\n",
    "ssh2-header": "K=---- BEGIN SSH2 PUBLIC KEY ----\n",
    "putty": "K=PuTTY-User-Key-File-2: ssh-rsa\nEncryption: none\n",
    "continuation": "K=FAKEfirst\\\nFAKEsecond\n",
    "nbsp-end": "K=FAKEvalue\u00a0\n",
    "nbsp-start": "K=\u00a0FAKEvalue\n",
    "nbsp-before-hash": "K=FAKEvalue\u00a0#tail\n",
    "nbsp-before-quote": 'K=\u00a0"FAKEvalue"\n',
    "line-separator-end": "K=FAKEvalue\u2028\n",
    "file-separator-end": "K=FAKEvalue\x1c\n",
    "form-feed-end": "K=FAKEvalue\x0c\n",
    # Values that a shell reads as going on to the next line.
    "backslash-name=text": f"K=FAKEfirst\\\n{TAIL}=more\n",
    "backslash-upper=text": "K=FAKEfirst\\\nFAKETAIL=more\n",
    "backslash-blank-name": "K=FAKEfirst\\\nFAKE_TAIL=\n",
    "backslash-comment": f"K=FAKEfirst\\\n# {TAIL}\n",
    "backslash-section": f"K=FAKEfirst\\\n[{TAIL}]\n",
    "backslash-quoted": f'K="FAKEfirst"\\\n{TAIL}=more\n',
    "backslash-crlf": f"K=FAKEfirst\\\r\n{TAIL}=more\r\n",
    "backslash-last-line": "K=FAKEfirst\\\n",
    "array": "K=(\nfake=a\n)\n",
    "brace": 'K={\nfake_a="b"\n}\n',
    "square": "K=[\nfake=a\n]\n",
    "heredoc": "K=$(cat <<EOF\nfake_x=1\nEOF\n)\n",
    "parameter-open": "K=pre${FAKE:-\nfake=x}\n",
    "ansi-quote": "K=$'FAKEfirst\nfake=x'\n",
    "locale-quote": 'K=$"FAKEfirst\nfake=x"\n',
    "quote-inside": 'K=pre"FAKEfirst\nfake=x"\n',
    "apostrophe-inside": "K=pre'FAKEfirst\nfake=x'\n",
    "backtick-inside": "K=pre`FAKEfirst\nfake=x`\n",
    "json-open-string": 'K={"a":"FAKEfirst\nfake=x"}\n',
    "indented": f"K=FAKEfirst\n    {TAIL}=more\n",
    "indented-after-comment": "K=FAKEfirst\n# note\n\tTAIL=more\n",
    # The space is dropped from the value, which then ends in a bare backslash.
    "backslash-space": "K=FAKEfirst\\ \nPORT_X=1\n",
    "backslash-tab": "K=FAKEfirst\\\t\nPORT_X=1\n",
    "backslash-space-crlf": "K=FAKEfirst\\ \r\nPORT_X=1\r\n",
    "backslash-space-comment": "K=FAKEfirst\\ # note\nPORT_X=1\n",
    "backslash-space-last-line": "K=FAKEfirst\\ \n",
}


@pytest.mark.parametrize("side", ["local", "remote"])
@pytest.mark.parametrize("shape", CUT)
def test_push_never_cuts(run, tmp_path, side, shape):
    local, remote = (CUT[shape], "K=old\n") if side == "local" else ("K=new\n", CUT[shape])
    r, rp = _push(run, tmp_path, local, remote)
    assert r.returncode == 1, r.stdout
    assert rp.read_bytes() == remote.encode()
    assert _tree(rp.parent) == ["remote.env"]
    assert "MERGED" not in r.stdout
    assert "FAKE" not in (r.stdout + r.stderr).upper()


ORDINARY = (
    "# app\n## part\n#-----\n#=====\n#\n#API_KEY=old\n#export OTHER=1\n\n"
    'K="-----BEGIN PRIVATE\x20KEY-----\nFAKEbody=\n-----END PRIVATE\x20KEY-----"\n'
    "A=fake value with spaces  \t\n\n# comment\nSMTP_HOST=\n"
    "B='fake\nsecond=line\n#not a comment'\n"
    "export C=fake#hash # a note\nlower=x\nmixed_Case=y\n"
    "D=-----BEGIN X-----\\nFAKE\\n-----END X-----\nE_BLANK=\nLAST_ONE=\n"
    'F="fake\u00a0"\nG="a" # note\n'
)


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"], ids=["plain", "bom"])
def test_push_takes_ordinary_files_whole(run, tmp_path, eol, bom):
    local = bom + ORDINARY.replace("\n", eol).encode()
    remote = bom + ("A=old\nK=old\nB=old\nC=old\nD=old\nZ=1\n").replace("\n", eol).encode()
    r, rp = _push(run, tmp_path, local, remote, keys="K,A,B,C,D")
    assert r.returncode == 0, r.stderr
    want = [
        "A=fake value with spaces",
        'K="-----BEGIN PRIVATE\x20KEY-----\nFAKEbody=\n-----END PRIVATE\x20KEY-----"',
        "B='fake\nsecond=line\n#not a comment'",
        "export C=fake#hash # a note",
        "D=-----BEGIN X-----\\nFAKE\\n-----END X-----",
        "Z=1",
    ]
    assert rp.read_bytes() == bom + "".join(v + "\n" for v in want).replace("\n", eol).encode()


def test_push_replaces_a_key_in_an_ordinary_remote_file(run, tmp_path):
    remote = ORDINARY
    r, rp = _push(run, tmp_path, "A=new\n", remote, keys="A")
    assert r.returncode == 0, r.stderr
    assert rp.read_text() == remote.replace("A=fake value with spaces  \t\n", "A=new\n")


@pytest.mark.parametrize(
    "after",
    ["export A", "set -a", "set +a", "set -euo pipefail", "[section]", "my.key=1", "2K_X=1"],
)
def test_push_accepts_a_plain_line_of_its_own(run, tmp_path, after):
    r, rp = _push(run, tmp_path, f"K=new\n{after}\n", f"K=old\n{after}\n")
    assert r.returncode == 0, r.stderr
    assert rp.read_text() == f"K=new\n{after}\n"


@pytest.mark.parametrize("side", ["local", "remote"])
def test_push_refuses_a_line_that_only_starts_like_export(run, tmp_path, side):
    text = f"K=FAKEfirst\nexport {TAIL}=\n"
    local, remote = (text, "K=old\n") if side == "local" else ("K=new\n", text)
    r, rp = _push(run, tmp_path, local, remote)
    assert r.returncode == 1 and rp.read_text() == remote


# ── the remote backup ──────────────────────────────────────────────────────


def _git_init(folder: Path) -> None:
    folder.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)  # noqa: S607


def _ignored(folder: Path, name: str) -> bool:
    argv = ["git", "check-ignore", "-q", "--", name]
    return subprocess.run(argv, cwd=folder).returncode == 0  # noqa: S603


def test_push_backs_up_before_overwriting(run, tmp_path):
    far = tmp_path / "far"
    _git_init(far)
    (far / "remote.env").touch()
    (far / "remote.env").chmod(0o644)
    r, rp = _push(run, tmp_path, "K=fake-new\n", "K=fake-old\nZ=1\n")
    assert r.returncode == 0, r.stderr
    assert rp.read_text() == "K=fake-new\nZ=1\n"
    assert _bak(rp).read_text() == "K=fake-old\nZ=1\n"
    assert stat.S_IMODE(_bak(rp).stat().st_mode) == 0o600
    assert stat.S_IMODE(rp.stat().st_mode) == 0o644
    assert _ignored(far, _bak(rp).name)
    assert not _ignored(far, "remote.env.example")
    assert list(far.glob(".envtk-*")) == []
    assert "fake" not in r.stdout + r.stderr


def test_push_never_overwrites_a_backup_without_force(run, tmp_path):
    r, rp = _push(run, tmp_path, "K=one\n", "K=zero\n")
    assert r.returncode == 0, r.stderr
    lp = tmp_path / "local.env"
    lp.write_text("K=two\n")
    argv = ["push", "--keys", "K", "--local-env", str(lp), "--ssh-host", "h",
            "--remote-env", str(rp), "--apply"]
    r = run(*argv)
    assert r.returncode == 1 and "--force" in r.stderr and "MERGED" not in r.stdout
    assert (rp.read_text(), _bak(rp).read_text()) == ("K=one\n", "K=zero\n")
    r = run(*argv, "--force")
    assert r.returncode == 0, r.stderr
    assert (rp.read_text(), _bak(rp).read_text()) == ("K=two\n", "K=one\n")
    assert (rp.parent / ".gitignore").read_text().count("/remote.env.pre-push.bak") == 1


@pytest.mark.parametrize("extra", [[], ["--force"]], ids=["plain", "force"])
@pytest.mark.parametrize("existing", [False, True], ids=["no-backup", "backup"])
def test_push_writes_nothing_when_nothing_changes(run, tmp_path, extra, existing):
    far = tmp_path / "far"
    far.mkdir()
    (far / "remote.env").write_text("K=same\n")
    if existing:
        (far / "remote.env.pre-push.bak").write_text("K=older\n")
    ino = (far / "remote.env").stat().st_ino
    before = _tree(far)
    r, rp = _push(run, tmp_path, "K=same\n", "K=same\n", *extra)
    assert r.returncode == 0, r.stderr
    assert _tree(far) == before and rp.stat().st_ino == ino
    if existing:
        assert _bak(rp).read_text() == "K=older\n"
    assert "MERGED" not in r.stdout


def test_push_backs_up_before_appending(run, tmp_path):
    r, rp = _push(run, tmp_path, "K=new\n", "Z=1\n")
    assert r.returncode == 0, r.stderr
    assert _bak(rp).read_text() == "Z=1\n"


@pytest.mark.parametrize("extra", [[], ["--force"]], ids=["plain", "force"])
def test_push_does_not_write_through_a_symlink_at_the_backup(run, tmp_path, extra):
    far = tmp_path / "far"
    far.mkdir()
    victim = far / "victim"
    victim.write_text("untouched\n")
    (far / "remote.env.pre-push.bak").symlink_to(victim)
    r, rp = _push(run, tmp_path, "K=new\n", "K=old\n", *extra)
    assert victim.read_text() == "untouched\n"
    if extra:
        assert r.returncode == 0, r.stderr
        assert not _bak(rp).is_symlink() and _bak(rp).read_text() == "K=old\n"
    else:
        assert r.returncode == 1 and rp.read_text() == "K=old\n"


@pytest.mark.parametrize("name", ["r[1] x.env", "#remote", "!remote", "a*b.env"])
def test_push_ignores_a_backup_with_any_name(run, tmp_path, name):
    far = tmp_path / "far"
    _git_init(far)
    (far / name).write_text("K=old\n")
    (far / ".gitignore").write_bytes(b"caf\xe9")  # no final newline, not UTF-8
    lp = tmp_path / "local.env"
    lp.write_text("K=new\n")
    r = run("push", "--keys", "K", "--local-env", str(lp), "--ssh-host", "h",
            "--remote-env", str(far / name), "--apply")
    assert r.returncode == 0, r.stderr
    assert _ignored(far, f"{name}.pre-push.bak")
    assert (far / ".gitignore").read_bytes().startswith(b"caf\xe9\n")


def test_push_backs_up_beside_the_real_file_of_a_link(run, tmp_path):
    far, real = tmp_path / "far", tmp_path / "real"
    far.mkdir()
    real.mkdir()
    (real / "env").write_text("K=old\n")
    (far / "link").symlink_to(real / "env")
    lp = tmp_path / "local.env"
    lp.write_text("K=new\n")
    r = run("push", "--keys", "K", "--local-env", str(lp), "--ssh-host", "h",
            "--remote-env", str(far / "link"), "--apply")
    assert r.returncode == 0, r.stderr
    assert (far / "link").is_symlink() and (real / "env").read_text() == "K=new\n"
    assert (real / "env.pre-push.bak").read_text() == "K=old\n"


def _tampered(monkeypatch, tmp_path: Path, old: str, new: str) -> int:
    """Push K with `old` replaced by `new` in the remote script, to inject a remote fault."""

    def run_python(ssh_host, script):
        assert old in script
        r = subprocess.run(  # noqa: S603
            [sys.executable, "-"], input=script.replace(old, new), capture_output=True, text=True
        )
        return r.returncode == 0, r.stdout, r.stderr

    monkeypatch.setattr(fsutil, "ssh_run_python", run_python)
    (tmp_path / "local.env").write_text("K=fake-new-value\n")
    (tmp_path / "remote.env").write_text("K=fake-old\n")
    return cli.main(["push", "--keys", "K", "--local-env", str(tmp_path / "local.env"),
                     "--ssh-host", "h", "--remote-env", str(tmp_path / "remote.env"), "--apply"])


def test_push_fails_when_the_written_file_does_not_hold_the_whole_line(
    monkeypatch, tmp_path, capsys
):
    assert _tampered(monkeypatch, tmp_path, "f.write(data)", "f.write(data[:-4])") == 1
    assert (tmp_path / "remote.env").read_text() == "K=fake-old\n"
    assert _tree(tmp_path) == ["local.env", "remote.env"]
    assert "MERGED" not in capsys.readouterr().out


def test_push_fails_when_a_stray_quote_would_swallow_the_appended_line(run, tmp_path):
    # No injected fault: the remote's open quote and the appended value would become one value.
    r, rp = _push(run, tmp_path, 'K=fake"\n', 'X="open\n')
    assert r.returncode == 1 and "whole" in r.stderr
    assert rp.read_text() == 'X="open\n' and _tree(rp.parent) == ["remote.env"]


def test_push_has_the_backup_before_it_replaces(monkeypatch, tmp_path):
    fault = "raise OSError('injected')"
    assert _tampered(monkeypatch, tmp_path, "os.replace(new_tmp, remote_env)", fault) == 1
    assert (tmp_path / "remote.env").read_text() == "K=fake-old\n"
    assert (tmp_path / "remote.env.pre-push.bak").read_text() == "K=fake-old\n"
    assert list(tmp_path.glob(".envtk-*")) == []


# ── --ssh-host ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("apply", [[], ["--apply"]], ids=["dry", "apply"])
@pytest.mark.parametrize("host", ["-oProxyCommand=touch pwned", "-", "-v", "--", ""])
def test_push_refuses_a_hyphen_or_empty_host_before_ssh(run, tmp_path, apply, host):
    (tmp_path / "local.env").write_text("K=fake\n")
    r = run("push", "--keys", "K", "--local-env", "local.env", f"--ssh-host={host}",
            "--remote-env", "r.env", *apply)
    assert r.returncode == 1 and "--ssh-host" in r.stderr
    assert "pwned" not in r.stdout + r.stderr
    assert not (tmp_path / "ssh.log").exists() and not (tmp_path / "pwned").exists()


# ── replace preview ────────────────────────────────────────────────────────

SECRETS = (
    "# note fake-tok\nAPI_TOKEN=fake-token-123  # fake-tok\nURL=https://old.example.evil/x\n"
    "OTHER=abc\n"
)


@pytest.mark.parametrize(
    "extra",
    [[], ["--include-comments"], ["--no-word-boundary"], ["--keys", "API_TOKEN,URL"]],
    ids=" ".join,
)
def test_replace_preview_is_the_same_for_any_from(run, tmp_path, extra):
    env = tmp_path / "t.env"
    env.write_text(SECRETS)
    seen = set()
    for frm in ["fake-tok", "fake-tox", "fake-token-123", "old.example", "note", "zzz", "a"]:
        for to in ("x", "a-much-longer-replacement"):
            r = run("replace", "--env", str(env), "--from", frm, "--to", to, *extra)
            seen.add((r.returncode, r.stdout, r.stderr))
    assert len(seen) == 1, seen
    code, out, err = seen.pop()
    assert code == 0 and not err
    assert "API_TOKEN" in out and "URL" in out and ("OTHER" in out) == ("--keys" not in extra)
    for counted in ("changed", "total", "nothing to do", "no match", "ambiguous", "match(es)"):
        assert counted not in out
    assert env.read_text() == SECRETS and _tree(tmp_path) == ["bin", "t.env"]


# A --apply that writes nothing must not tell a matching --from from a non-matching one.
FAKE_ENV = "API_TOKEN=fake-token-123\n"
CANNOT_WRITE = {
    "backup-exists": [],
    "backup-is-env": ["--backup", "t.env"],
    "newline-in-name": ["--backup", "a\nb"],
    "backup-is-folder": ["--backup", "folder", "--force"],
    "no-such-folder": ["--backup", "nodir/b"],
    "name-too-long": ["--backup", "b" * 300],
    "gitignore-is-folder": [],
}


def _both(run, matching: str, other: str, *argv: str) -> subprocess.CompletedProcess[str]:
    apply = ["--to", "x", "--apply", *argv]
    a, b = (run("replace", "--from", frm, *apply) for frm in (matching, other))
    assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)
    for told in ("changed", "total", "ambiguous", "match(es)", "Traceback"):
        assert told not in a.stdout + a.stderr
    return a


@pytest.mark.parametrize("case", CANNOT_WRITE)
def test_replace_that_cannot_write_refuses_before_matching(run, tmp_path, case):
    (tmp_path / "t.env").write_text(FAKE_ENV)
    (tmp_path / "folder").mkdir()
    if case == "backup-exists":
        (tmp_path / "t.env.pre-replace.bak").write_text("OLD=fake\n")
    if case == "gitignore-is-folder":
        (tmp_path / ".gitignore").mkdir()
    before = _tree(tmp_path)
    r = _both(run, "fake-tok", "fake-tox", "--env", "t.env", "--no-word-boundary",
              *CANNOT_WRITE[case])
    assert r.returncode == 1 and r.stderr.startswith("ERROR: ")
    assert (tmp_path / "t.env").read_text() == FAKE_ENV
    assert set(_tree(tmp_path)) - {".gitignore"} == set(before) - {".gitignore"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a read-only folder")
@pytest.mark.parametrize("locked", ["backup", "env"])
def test_replace_refuses_a_read_only_folder_before_matching(run, tmp_path, locked):
    ro = tmp_path / "ro"
    ro.mkdir()
    env = ro / "t.env" if locked == "env" else tmp_path / "t.env"
    backup = ro / "b" if locked == "backup" else tmp_path / "b"
    env.write_text(FAKE_ENV)
    ro.chmod(0o500)
    try:
        r = _both(run, "fake-tok", "fake-tox", "--env", str(env), "--no-word-boundary",
                  "--backup", str(backup))
    finally:
        ro.chmod(0o700)
    assert r.returncode == 1 and env.read_text() == FAKE_ENV and not backup.exists()


def test_replace_refuses_under_a_file_size_limit_before_matching(run, tmp_path, monkeypatch):
    resource = pytest.importorskip("resource")
    real = subprocess.run

    def limited(*a, **k):
        k["preexec_fn"] = lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        k["env"] = {**k["env"], "PYTHONDONTWRITEBYTECODE": "1"}
        return real(*a, **k)

    (tmp_path / "t.env").write_text(FAKE_ENV)
    monkeypatch.setattr(subprocess, "run", limited)
    r = _both(run, "fake-tok", "fake-tox", "--env", "t.env", "--no-word-boundary")
    assert r.returncode == 1 and (tmp_path / "t.env").read_text() == FAKE_ENV
    assert not list(tmp_path.glob(".envtk-*")) and not list(tmp_path.glob("*.bak"))


@pytest.mark.parametrize("name", ["t.env", "t.env.pre-replace.bak"])
def test_replace_refuses_a_sticky_folder_file_of_another_user_before_matching(
    tmp_path, monkeypatch, capsys, name
):
    env = tmp_path / "t.env"
    env.write_text(FAKE_ENV)
    (tmp_path / name).write_text(FAKE_ENV)
    tmp_path.chmod(0o1700)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(env).st_uid + 1)
    seen = set()
    for frm in ("fake-tok", "fake-tox"):
        code = cli.main(["replace", "--env", str(env), "--from", frm, "--to", "x",
                         "--no-word-boundary", "--apply", "--force"])
        seen.add((code, *capsys.readouterr()))
    assert len(seen) == 1, seen
    assert seen.pop()[0] == 1 and env.read_text() == FAKE_ENV


@pytest.mark.parametrize(
    ("body", "matching"),
    [
        ("A=old.example.evil.com\n", "old.example"),  # ambiguous only
        ("A=zz.zz.zz\n", "zz.zz"),  # a match that overlaps a skipped one
        ("# zz.zz.zz\nA=1\n", "zz.zz"),
    ],
)
def test_replace_nothing_to_do_is_the_same_as_no_match(run, tmp_path, body, matching):
    (tmp_path / "t.env").write_text(body)
    r = _both(run, matching, "qq.qq", "--env", "t.env", "--include-comments")
    assert r.returncode == 0 and "nothing to do" in r.stdout
    assert (tmp_path / "t.env").read_text() == body
    assert not (tmp_path / "t.env.pre-replace.bak").exists()


def test_replace_changes_a_match_beside_an_overlapping_skipped_one(run, tmp_path):
    (tmp_path / "t.env").write_text("A=zz.zz.zz zz.zz\n")
    r = run("replace", "--env", "t.env", "--from", "zz.zz", "--to", "n", "--apply")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "t.env").read_text() == "A=zz.zz.zz n\n"


@pytest.mark.parametrize("bad", ["--from", "--to"])
def test_replace_refuses_text_that_is_not_utf8_before_matching(run, tmp_path, bad):
    (tmp_path / "t.env").write_text(FAKE_ENV)
    other = {"--from": "--to", "--to": "--from"}[bad]
    seen = set()
    for value in ("fake", "nope"):
        r = run("replace", "--env", "t.env", bad, "\udcff", other, value, "--no-word-boundary",
                "--apply")
        seen.add((r.returncode, r.stdout, r.stderr))
    assert len(seen) == 1, seen
    code, _, err = seen.pop()
    assert code == 1 and "UTF-8" in err and "Traceback" not in err


def test_replace_prints_no_count_when_the_write_fails(tmp_path, monkeypatch, capsys):
    env = tmp_path / "t.env"
    env.write_text(FAKE_ENV)
    real = fsutil.write_secure_bytes

    def fail(path, data, owner=None):
        if path == env:
            raise OSError(5, "I/O error")
        return real(path, data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", fail)
    code = cli.main(["replace", "--env", str(env), "--from", "fake-tok", "--to", "x",
                     "--no-word-boundary", "--apply"])
    out, err = capsys.readouterr()
    assert code == 3 and "changed" not in out + err and "total" not in out + err


def test_replace_apply_still_counts(run, tmp_path):
    (tmp_path / "t.env").write_text("A=old.example\nB=x\n")
    r = run("replace", "--env", "t.env", "--from", "old.example", "--to", "new.example", "--apply")
    assert r.returncode == 0, r.stderr
    assert "A: 1 changed" in r.stdout and "total: 1 replacement(s)" in r.stdout
    assert (tmp_path / "t.env").read_text() == "A=new.example\nB=x\n"


# ── replace, migrate and reorg never print a leftover piece ────────────────

LEFTOVER = {
    "tail=": f"K=FAKEfirst\n{TAIL}=\n",
    "tail-twice": f"K=FAKEfirst\n{TAIL}=\nB=1\n{TAIL}=\n",
    "tail=text": f"K=FAKEfirst\n{TAIL}=FAKEmore\n",
    "tail==": f"K=Basic FAKE.abc\n{TAIL}==\n",
    "tail==text": f"K=FAKEfirst\n{TAIL}==FAKEmore\n",
    "lower-tail=": "K=FAKEfirst\nfaketail=\n",
    "lower-tail==": "K=FAKEfirst\nfaketail==\n",
    "base64-64": f"K={W64}\n{TAIL}a=\n",
    "middle-line": f"K=FAKEfirst\nname=FAKEmid\n{TAIL}=\n",
    "after-blank": f"K=FAKEfirst\n\n{TAIL}=\n",
    "begin-end-commented": f"# K=-----BEGIN X-----\n{TAIL}=\n# -----END X-----\n",
    "commented-begin": f"# K=-----BEGIN X-----\n{TAIL}=\n",
    "header-dots": f"K=-----BEGIN X-----...\n{TAIL}=\n",
    "header-note": f"K=-----BEGIN X----- # note\n{TAIL}=\n",
    "header-blank": f"K=-----BEGIN X-----\n\n{TAIL}=\n",
    "header-no-end": f"K=-----BEGIN X-----\n{TAIL}=\n",
    "end-commented": f"K=-----BEGIN X-----\n{TAIL}=\n# -----END X-----\n",
    "ssh2": f"K=---- BEGIN X ----\n{TAIL}=\n---- END X ----\n",
    "putty": f"PuTTY-User-Key-File-2: ssh-rsa\nPrivate-Lines: 1\n{TAIL}=\n",
    "no-begin": f"K=\n{TAIL}=\n-----END X-----\n",
    "glued-quote": f'K="a"b\n{TAIL}=\n',
    "triple-quote": f'K="""\n{TAIL}=\n"""\n',
    "triple-declarations": 'K="""\nfake=body\n"""\n',
    "backtick": f"K=`\n{TAIL}=\n`\n",
    "never-closed": f'K="FAKEopen\n{TAIL}=\n',
    "text-after-close": f'K="FAKEa\n{TAIL}"x\n',
    "dashed-name": f"my-key=FAKEfirst\n{TAIL}=\n",
    "backslash-name=text": f"K=FAKEfirst\\\n{TAIL}=FAKEmore\n",
    "backslash-upper=text": "K=FAKEfirst\\\nFAKETAIL=more\n",
    "backslash-blank-name": "K=FAKEfirst\\\nFAKE_TAIL=\n",
    "backslash-comment": f"K=FAKEfirst\\\n# {TAIL}\n",
    "backslash-quoted": f'K="FAKEfirst"\\\n{TAIL}=FAKEmore\n',
    "backslash-last-line": "Z=1\nK=FAKEfirst\\\n",
    "array-open": "K=(\nFAKE=a\n",
    "brace-open": f'K={{\n{TAIL}="b"\n',
    "heredoc-open": f"K=$(cat <<EOF\n{TAIL}=1\n",
    "ansi-quote": "K=$'FAKEfirst\nfake_tail=x'\n",
    "locale-quote": 'K=$"FAKEfirst\nfake_tail=x"\n',
    "quote-inside": f'K=pre"FAKEfirst\n{TAIL}=x"\n',
    "backtick-inside": f"K=pre`FAKEfirst\n{TAIL}=x`\n",
    "json-open-string": f'K={{"a":"FAKEfirst\n{TAIL}=x"}}\n',
    "indented": f"K=FAKEfirst\n    {TAIL}=more\n",
    "backslash-space": "K=FAKEfirst\\ \nPORT_X=1\n",
    "backslash-tab": "K=FAKEfirst\\\t\nPORT_X=1\n",
    "backslash-space-comment": "K=FAKEfirst\\ # note\nPORT_X=1\n",
    "backslash-space-last-line": "Z=1\nK=FAKEfirst\\ \n",
}
COMMANDS = ["replace", "migrate", "reorg-structure", "reorg-fix-inline"]


def _command(command: str) -> list[str]:
    return {
        "replace": ["replace", "--env", ".env", "--from", "FAKEfirst", "--to", "x"],
        "migrate": ["migrate"],
        "reorg-structure": ["reorg", "--target", ".env", "--structure", ".env.example"],
        "reorg-fix-inline": ["reorg", "--target", ".env", "--fix-inline"],
    }[command]


@pytest.mark.parametrize("apply", [[], ["--apply"]], ids=["dry", "apply"])
@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("shape", LEFTOVER)
def test_no_leftover_piece_is_printed(run, tmp_path, shape, command, apply):
    (tmp_path / ".env.example").write_text("K=\n")
    env = tmp_path / ".env"
    env.write_text(LEFTOVER[shape])
    before = _tree(tmp_path)
    r = run(*_command(command), *apply)
    out = (r.stdout + r.stderr).upper()
    assert r.returncode == 1, r.stdout
    assert "FAKE" not in out and "NAME" not in out.replace("KEY NAME", "")
    assert "LINE " in r.stderr.upper()
    assert env.read_text() == LEFTOVER[shape] and _tree(tmp_path) == before


ORDINARY_ENV = (
    "# app\n\n"
    'K="-----BEGIN PRIVATE\x20KEY-----\nFAKEbody=\n-----END PRIVATE\x20KEY-----"\n'
    "API_KEY=fake # note\nEMPTY=\nPORT2=\nlower=x\nmixed_Case=y\nsnake_name=z\n"
    "export TOKEN=fake\nQ='a\nb=\nc'\nT=\"\"\"fake\"\"\"\nS=`fake`\n"
)


@pytest.mark.parametrize("apply", [[], ["--apply"]], ids=["dry", "apply"])
@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_ordinary_files_still_work(run, tmp_path, eol, command, apply):
    text = ORDINARY_ENV
    if command == "replace":  # refuses a value over several lines and a triple quote
        text = "# app\n\nAPI_KEY=fake # note\nEMPTY=\nlower=x\nmy.key=1\nexport TOKEN=fake\n"
    (tmp_path / ".env.example").write_bytes(text.replace("\n", eol).encode())
    (tmp_path / ".env").write_bytes(text.replace("\n", eol).encode())
    r = run(*_command(command), *apply)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("gap", [" ", "\t", " # note"], ids=["space", "tab", "comment"])
def test_rewrites_refuse_a_hidden_backslash_in_a_crlf_file(run, tmp_path, gap, command):
    body = f"K=FAKEfirst\\{gap}\r\nPORT_X=1\r\n".encode()
    (tmp_path / ".env.example").write_text("K=\nPORT_X=\n")
    (tmp_path / ".env").write_bytes(body)
    before = _tree(tmp_path)
    r = run(*_command(command), "--apply")
    assert r.returncode == 1 and "line " in r.stderr, r.stdout
    assert (tmp_path / ".env").read_bytes() == body and _tree(tmp_path) == before


@pytest.mark.parametrize("line", ["set -a", "set +a", "[section]", "export Q"])
def test_reorg_fix_inline_takes_a_shell_line(run, tmp_path, line):
    (tmp_path / ".env").write_text(f"{line}\nA=1 # c\n")
    r = run("reorg", "--target", ".env", "--fix-inline", "--apply")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / ".env").read_text() == f"{line}\n# c\nA=1\n"


@pytest.mark.parametrize("name", ["my-key=", "my-key = ", "my.key="])
def test_reorg_fix_inline_refuses_an_open_quote_under_any_name(run, tmp_path, name):
    text = f'{name}"FAKEa\nB=FAKEb # FAKEc"\n'
    (tmp_path / ".env").write_text(text)
    r = run("reorg", "--target", ".env", "--fix-inline", "--apply")
    assert r.returncode == 1 and "line 1" in r.stderr
    assert (tmp_path / ".env").read_text() == text


@pytest.mark.parametrize("command", ["migrate", "reorg-structure"])
def test_a_declared_key_is_a_clear_declaration(run, tmp_path, command):
    text = "url=\nsmtpHost=\nOdd=\n"
    (tmp_path / ".env.example").write_text(text)
    (tmp_path / ".env").write_text(text)
    r = run(*_command(command), "--apply")
    assert r.returncode == 0, r.stderr


def test_a_renamed_key_is_declared(run, tmp_path):
    (tmp_path / ".env.example").write_text("URL=\n")
    (tmp_path / ".env").write_text("oldUrl=\n")
    r = run("migrate", "--renames", "oldUrl=URL", "--apply")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize(
    "argv",
    [
        ["migrate", "--template", ".env"],
        ["migrate", "--template", "link.example"],
        ["reorg", "--target", ".env", "--structure", ".env"],
        ["reorg", "--target", ".env", "--structure", "link.example"],
    ],
    ids=" ".join,
)
def test_a_file_cannot_declare_its_own_leftover(run, tmp_path, argv):
    (tmp_path / ".env").write_text(f"K=FAKEfirst\n{TAIL}=\n")
    (tmp_path / "link.example").symlink_to(".env")
    r = run(*argv)
    assert r.returncode == 1 and "line 2" in r.stderr
    assert "FAKE" not in (r.stdout + r.stderr).upper()


# ── template hint comments ─────────────────────────────────────────────────

LIVE = "# FAKEcomment-above\nA=\nB=none  # FAKEcomment-inline\n"


@pytest.mark.parametrize("apply", [[], ["--apply"]], ids=["dry", "apply"])
@pytest.mark.parametrize(
    "case",
    ["env", "symlink-to-env", "hardlink-to-env", "other-name", "link-to-other-name", "env-example"],
)
def test_migrate_never_prints_live_comments(run, tmp_path, case, apply):
    env = tmp_path / ".env"
    env.write_text(LIVE)
    argv = ["--template", ".env"]
    if case == "symlink-to-env":
        (tmp_path / ".env.example").symlink_to(".env")
        argv = []
    elif case == "hardlink-to-env":
        os.link(env, tmp_path / ".env.example")
        argv = []
    elif case == "other-name":
        (tmp_path / "prod.env").write_text(LIVE)
        argv = ["--template", "prod.env"]
    elif case == "link-to-other-name":
        (tmp_path / "prod.env").write_text(LIVE)
        (tmp_path / ".env.example").symlink_to("prod.env")
        argv = []
    elif case == "env-example":
        env.rename(tmp_path / "live.env.example")
        argv = ["--env", "live.env.example", "--template", "live.env.example"]
    r = run("migrate", *argv, *apply)
    assert r.returncode == 0, r.stderr
    assert "FAKEcomment" not in r.stdout + r.stderr
    assert "  - A" in r.stdout


@pytest.mark.parametrize(
    "name",
    [".env.example", ".env.template", ".env.sample", ".env.dist", ".env.defaults",
     "env.example", "env.template", ".env.example.txt", "app-example.env", "app_sample",
     "Config.SAMPLE", "link"],
)
def test_migrate_still_prints_hints_from_a_template(run, tmp_path, name):
    (tmp_path / ".env").write_text("A=\n")
    if name == "link":
        (tmp_path / "x.example").write_text("# hint-text\nA=\n")
        (tmp_path / name).symlink_to("x.example")
    else:
        (tmp_path / name).write_text("# hint-text\nA=\n")
    r = run("migrate", "--template", name)
    assert r.returncode == 0, r.stderr
    assert "  - A  # hint-text" in r.stdout


@pytest.mark.parametrize(
    "name", ["district.env", "distribution.env", "resampled.env", "templates.env", "nodefaults"]
)
def test_migrate_prints_no_hint_when_the_word_is_only_part_of_a_name_part(run, tmp_path, name):
    (tmp_path / ".env").write_text("A=\n")
    (tmp_path / name).write_text("# FAKEcomment\nA=\n")
    r = run("migrate", "--template", name)
    assert r.returncode == 0, r.stderr
    assert "  - A" in r.stdout and "FAKEcomment" not in r.stdout + r.stderr


# ── push needs the remote's own word that it ran ────────────────────────────


def _ssh(tmp_path: Path, body: str) -> None:
    (tmp_path / "bin" / "ssh").write_text("#!/bin/sh\n" + body)


NOT_RUN = {
    "menu-shell": 'cat >/dev/null\necho "Welcome. Unknown command."\n',
    "silent": "cat >/dev/null\n",
    "echoes-the-script": "cat\n",
    "script-cut-after-the-functions": 'shift\nsed "/^raw_bytes = /,\\$d" | "$@"\n',
    # sh's echo turns a written `\n` in the script into a real line break.
    "echoes-each-line": 'while IFS= read -r line; do echo "$line"; done\n',
    "error-text-quotes-the-script": 'sed "s/^/bash: line 1: /"\n',
    "shell-runs-the-script": "env -i PATH=/nonexistent /bin/sh 2>&1\nexit 0\n",
}


@pytest.mark.parametrize("host", NOT_RUN)
def test_push_fails_when_the_remote_does_not_confirm(run, tmp_path, host):
    _ssh(tmp_path, NOT_RUN[host])
    r, rp = _push(run, tmp_path, "K=fake-new\n", "K=fake-old\n")
    assert r.returncode == 1 and "did not confirm" in r.stderr, r.stdout + r.stderr
    assert rp.read_text() == "K=fake-old\n"
    assert "fake-new" not in r.stdout + r.stderr


@pytest.mark.parametrize("said", ["", "MERGED:K"], ids=["nothing", "merged"])
def test_push_fails_when_ssh_fails_with_no_error_text(run, tmp_path, said):
    _ssh(tmp_path, f"cat >/dev/null\necho '{said}'\nexit 255\n")
    r, _ = _push(run, tmp_path, "K=fake-new\n", "K=fake-old\n")
    assert r.returncode == 1 and "remote merge failed" in r.stderr


def test_push_reads_remote_output_that_is_not_utf8(run, tmp_path):
    _ssh(tmp_path, 'shift\nprintf "caf\\351\\n"\nprintf "caf\\351\\n" >&2\nexec "$@"\n')
    r, rp = _push(run, tmp_path, "K=fake-new\n", "K=fake-old\n")
    assert r.returncode == 0 and "MERGED:K" in r.stdout, r.stderr
    assert "Traceback" not in r.stderr and rp.read_text() == "K=fake-new\n"


@pytest.mark.parametrize("remote", ["K=fake-new\n", "K=fake-old\n"], ids=["unchanged", "merged"])
def test_push_takes_a_confirmation_after_a_banner_with_no_line_break(run, tmp_path, remote):
    _ssh(tmp_path, 'shift\nprintf "\\033]0;title\\007"\nexec "$@"\n')
    r, rp = _push(run, tmp_path, "K=fake-new\n", remote)
    assert r.returncode == 0, r.stderr
    assert rp.read_text() == "K=fake-new\n"


def test_push_appends_below_an_escaped_space(run, tmp_path):
    r, rp = _push(run, tmp_path, "K=new\n", "A=x\\ \n")
    assert r.returncode == 0, r.stderr
    assert rp.read_text() == "A=x\\ \nK=new\n"


def test_the_remote_script_is_plain_ascii():
    assert cli._remote_merge_script("/far/\u00e9", {"K": "K=\u00e9"}).isascii()


def test_help_says_what_the_commands_do(run):
    top = " ".join(run("--help").stdout.split())
    assert "never a real value" not in top and "never secret values" not in top
    assert "[A-Za-z0-9_-]" in "".join(run("replace", "--help").stdout.split())


# ── open values ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("side", ["local", "remote"])
def test_push_refuses_a_key_that_continues_the_line_above(run, tmp_path, side):
    text = "A=FAKEfirst\\\nK=FAKEsecond\n"
    local, remote = (text, "K=old\n") if side == "local" else ("K=new\n", text)
    r, rp = _push(run, tmp_path, local, remote)
    assert r.returncode == 1 and rp.read_text() == remote
    assert "FAKE" not in (r.stdout + r.stderr).upper()
    assert side == "remote" or "check the lines around it" in r.stderr


def test_push_does_not_append_below_a_continued_line(run, tmp_path):
    r, rp = _push(run, tmp_path, "K=new\n", "A=FAKEfirst\\\n")
    assert r.returncode == 1 and rp.read_text() == "A=FAKEfirst\\\n"
    assert _tree(rp.parent) == ["remote.env"] and "FAKE" not in (r.stdout + r.stderr).upper()


def test_push_appends_below_a_comment_that_ends_in_a_backslash(run, tmp_path):
    r, rp = _push(run, tmp_path, "K=new\n", "# see C:\\\n")
    assert r.returncode == 0, r.stderr
    assert rp.read_text() == "# see C:\\\nK=new\n"


# Brackets, braces, `$`, quote marks and backslashes that leave nothing open.
PLAIN = [
    "A=p@ss(word", "B=a{b", "C=x}y", "D=[::1]:80", "E={SSHA}fakehash", 'F={"a": 1}',
    "G=${HOME}/x", "H=$(date)", "I=pa$$word", "J=$2b$12$fakehash", "K=O'Brien",
    'L=a"b', "M=(a) (b)", "N=C:\\dir\\\\", "P=a\\ b", "Q=v # (open \\", "R=$'a\\'b'",
    "S=[x]", 'T=pre"a b"post', "U=trailing$", "V=it\\'s", 'W="it\'s"',
]
PLAIN_ENV = "".join(f"{line}\n# don't edit, see {{note\n" for line in PLAIN)


def test_push_takes_values_with_brackets_and_quote_marks(run, tmp_path):
    keys = ",".join(line.partition("=")[0] for line in PLAIN)
    r, rp = _push(run, tmp_path, PLAIN_ENV, "", keys=keys)
    assert r.returncode == 0, r.stderr
    assert sorted(rp.read_text().splitlines()) == sorted(PLAIN)


@pytest.mark.parametrize("command", COMMANDS)
def test_rewrites_take_values_with_brackets_and_quote_marks(run, tmp_path, command):
    (tmp_path / ".env.example").write_text(PLAIN_ENV)
    (tmp_path / ".env").write_text(PLAIN_ENV)
    r = run(*_command(command), "--apply")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    "text", ["  A=1\n  B=2\n", 'A="q"\n  B=2\n', "A=1\n  # note\nB=2\n"],
    ids=["all-indented", "below-quoted", "indented-comment"],
)
def test_indented_files_that_leave_nothing_open_still_work(run, tmp_path, command, text):
    (tmp_path / ".env.example").write_text(text)
    (tmp_path / ".env").write_text(text)
    r = run(*_command(command), "--apply")
    assert r.returncode == 0, r.stderr
    r, _ = _push(run, tmp_path, text, "A=old\n", keys="A")
    assert r.returncode == 0, r.stderr

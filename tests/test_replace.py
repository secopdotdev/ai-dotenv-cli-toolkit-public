"""Hermetic tests for `env-toolkit replace`. Synthetic fixtures only (fake values)."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from env_toolkit import fsutil
from env_toolkit.cli import main

CANARY = "x-fake-CANARY-secret-9Z"


def _env(tmp: Path, body: bytes | str, name: str = "t.env") -> Path:
    p = tmp / name
    p.write_bytes(body.encode() if isinstance(body, str) else body)
    return p


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    try:
        rc = main(["replace", *argv])
    except SystemExit as e:  # argparse usage errors
        rc = int(e.code) if isinstance(e.code, int) else 1
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


BASE = (
    "# header old.example comment\n"
    "\n"
    "A_URL=https://x.old.example/a\n"
    "B_HOST=old.example\n"
    "C_HOST=auth.old.example\n"
    "D_NOT=notold.example\n"
    "E_DASH=my-old.example\n"
    f"S_SECRET={CANARY}\n"
)


def test_dry_run_default_writes_nothing_and_prints_names_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, BASE)
    rc, out, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "new.example")
    assert rc == 0
    assert p.read_text() == BASE
    assert not (tmp_path / "t.env.pre-replace.bak").exists()
    for k in ("A_URL", "B_HOST", "C_HOST"):
        assert k in out
    assert "total" not in out  # counts appear at --apply only
    assert "https://" not in out and "new.example" not in out
    assert CANARY not in out + err
    assert "x.old" not in out


def test_apply_word_boundary_default(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _env(tmp_path, BASE)
    rc, out, err = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.test", "--apply"
    )
    assert rc == 0, err
    got = p.read_text().split("\n")
    assert got[0] == "# header old.example comment"
    assert got[2] == "A_URL=https://x.n.test/a"
    assert got[3] == "B_HOST=n.test"
    assert got[4] == "C_HOST=auth.n.test"
    assert got[5] == "D_NOT=notold.example"
    assert got[6] == "E_DASH=my-old.example"
    assert got[7] == f"S_SECRET={CANARY}"
    assert CANARY not in out + err
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    bak = tmp_path / "t.env.pre-replace.bak"
    assert bak.read_text() == BASE
    assert stat.S_IMODE(os.stat(bak).st_mode) == 0o600


def test_no_word_boundary_plain_substring(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, BASE)
    rc, _, err = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.test",
        "--no-word-boundary", "--apply",
    )
    assert rc == 0, err
    got = p.read_text().split("\n")
    assert got[5] == "D_NOT=notn.test"
    assert got[6] == "E_DASH=my-n.test"


def test_case_sensitive(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _env(tmp_path, "A=OLD.EXAMPLE\nB=old.example\n")
    rc, _, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 0
    assert p.read_text() == "A=OLD.EXAMPLE\nB=n.t\n"


def test_keys_restrict_and_report_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, BASE)
    rc, out, _ = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.t",
        "--keys", "B_HOST", "--apply",
    )
    assert rc == 0
    got = p.read_text().split("\n")
    assert got[2] == "A_URL=https://x.old.example/a"
    assert got[3] == "B_HOST=n.t"
    assert "skipped" in out and "A_URL" in out


def test_keys_unknown_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _env(tmp_path, BASE)
    rc, out, err = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--keys", "NOPE", "--apply"
    )
    assert rc == 1
    assert "NOPE" in err
    assert p.read_text() == BASE


def test_include_comments(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _env(tmp_path, "# see old.example\nA=old.example  # of old.example\n")
    rc, _, _ = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.t",
        "--include-comments", "--apply",
    )
    assert rc == 0
    assert p.read_text() == "# see n.t\nA=n.t  # of n.t\n"


def test_inline_comment_preserved_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "A=old.example   # old.example stays\nB='old.example' # c\nC=\"a.old.example\"\n"
    p = _env(tmp_path, body)
    rc, _, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 0
    assert p.read_text() == "A=n.t   # old.example stays\nB='n.t' # c\nC=\"a.n.t\"\n"


def test_export_prefix_and_hash_inside_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "export A=u#old.example\n")
    rc, _, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 0
    assert p.read_text() == "export A=u#n.t\n"


def test_crlf_and_bom_preserved(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    raw = b"\xef\xbb\xbfA=old.example\r\n# c\r\nB=y\r\n"
    p = _env(tmp_path, raw)
    rc, _, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 0
    assert p.read_bytes() == b"\xef\xbb\xbfA=n.t\r\n# c\r\nB=y\r\n"


def test_mixed_eol_and_no_trailing_newline_preserved(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, b"A=old.example\r\nB=old.example\nC=old.example")
    rc, _, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 0
    assert p.read_bytes() == b"A=n.t\r\nB=n.t\nC=n.t"


def test_nothing_to_do_exit0_no_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=zzz\n")
    rc, out, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 0
    assert "nothing to do" in out.lower()
    assert not (tmp_path / "t.env.pre-replace.bak").exists()
    assert p.read_text() == "A=zzz\n"


@pytest.mark.parametrize(
    "frm,to",
    [("", "b"), ("a", ""), ("same.example", "same.example"), ("a\nb", "c"), ("a", "c\r")],
)
def test_refuse_bad_from_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], frm: str, to: str
) -> None:
    p = _env(tmp_path, f"A=same.example {CANARY}\n")
    rc, out, err = _run(capsys, "--env", str(p), "--from", frm, "--to", to, "--apply")
    assert rc == 1
    assert p.read_text() == f"A=same.example {CANARY}\n"
    assert CANARY not in out + err
    assert not (tmp_path / "t.env.pre-replace.bak").exists()


def test_refuse_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, _, err = _run(
        capsys, "--env", str(tmp_path / "nope.env"), "--from", "a", "--to", "b", "--apply"
    )
    assert rc == 1
    assert "not found" in err


def test_refuse_duplicate_keys(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    body = f"DUP=old.example\nOK=1\nDUP={CANARY}\nexport OK=2\n"
    p = _env(tmp_path, body)
    rc, out, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 1
    assert "DUP" in err and "OK" in err and "dedupe" in err.lower()
    assert CANARY not in out + err
    assert p.read_text() == body
    assert not (tmp_path / "t.env.pre-replace.bak").exists()


@pytest.mark.parametrize(
    "body",
    [
        f"A=old.example\rB={CANARY}\n",  # bare CR mid-line
        f"A=old.example\n B : {CANARY}\n",  # colon separator
        f"A = {CANARY}\n",  # space around =
        f"just-text {CANARY}\n",  # no separator
        f"A=\"{CANARY}\nB=2\n",  # unterminated quote
        f"A={CANARY}\r",  # trailing bare CR
    ],
)
def test_refuse_ambiguous_syntax(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str
) -> None:
    p = _env(tmp_path, body)
    rc, out, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 1
    assert CANARY not in out + err
    assert p.read_bytes() == body.encode()
    assert not (tmp_path / "t.env.pre-replace.bak").exists()


def test_refuse_non_utf8_without_leak(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = f"A={CANARY}\nB=\xff\xfe\n".encode("latin-1")
    p = _env(tmp_path, raw)
    rc, out, err = _run(capsys, "--env", str(p), "--from", "a", "--to", "b", "--apply")
    assert rc == 1
    assert CANARY not in out + err


def test_backup_exists_refused_then_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    bak = _env(tmp_path, "OLDBACKUP\n", "t.env.pre-replace.bak")
    rc, _, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 1
    assert "exists" in err
    assert p.read_text() == "A=old.example\n"
    assert bak.read_text() == "OLDBACKUP\n"
    rc, _, _ = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply", "--force"
    )
    assert rc == 0
    assert bak.read_text() == "A=old.example\n"
    assert p.read_text() == "A=n.t\n"


def test_custom_backup_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _env(tmp_path, "A=old.example\n")
    b = tmp_path / "custom.bak"
    rc, _, _ = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.t",
        "--backup", str(b), "--apply",
    )
    assert rc == 0
    assert b.read_text() == "A=old.example\n"


def test_backup_is_written_before_env(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    bak = tmp_path / "t.env.pre-replace.bak"
    real = fsutil.write_secure_bytes
    seen: list[bool] = []

    def spy(path: Path, data: bytes, owner=None):
        if path == p:
            seen.append(bak.exists() and bak.read_bytes() == b"A=old.example\n")
        return real(path, data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", spy)
    rc, _, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 0
    assert seen == [True]


def test_verify_failure_exit1_reports_backup_and_restores_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    body = f"A=old.example\nS={CANARY}\n"
    p = _env(tmp_path, body)
    real = fsutil.write_secure_bytes

    def corrupt(path: Path, data: bytes, owner=None):
        if path == p:  # a write that also clobbers an untargeted value
            data = data.replace(CANARY.encode(), b"zq-clobbered")
        return real(path, data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", corrupt)
    rc, out, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 3
    assert "verif" in err.lower()
    assert str(tmp_path / "t.env.pre-replace.bak") in err + out
    assert CANARY not in out + err and "zq-clobbered" not in out + err
    assert (tmp_path / "t.env.pre-replace.bak").read_text() == body
    assert "zq-clobbered" in p.read_text()  # nothing silently restored


def test_verify_catches_key_rename(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\nB=1\n")
    real = fsutil.write_secure_bytes

    def corrupt(path: Path, data: bytes, owner=None):
        return real(path, data.replace(b"B=1", b"C=1") if path == p else data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", corrupt)
    rc, _, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--apply")
    assert rc == 3 and "verif" in err.lower()


def test_verify_catches_untargeted_key_value_change_with_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\nB=old.example\n")
    real = fsutil.write_secure_bytes

    def corrupt(path: Path, data: bytes, owner=None):
        return real(path, data.replace(b"B=old.example", b"B=n.t") if path == p else data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", corrupt)
    rc, _, err = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--keys", "A", "--apply"
    )
    assert rc == 3 and "verif" in err.lower()


def test_usage_error_exit2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, _, _ = _run(capsys, "--env", str(tmp_path / "x"))
    assert rc == 2


def test_no_value_leak_on_dry_run_with_all_features(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, f"A='{CANARY}/old.example'  # {CANARY}\nB={CANARY}\n")
    rc, out, err = _run(
        capsys, "--env", str(p), "--from", "old.example", "--to", "n.t", "--include-comments"
    )
    assert rc == 0
    assert CANARY not in out + err


# ---------------- symlinks, unsafe arguments, verifier ----------------
from env_toolkit import verifier  # noqa: E402

ARGS = ("--from", "old.example", "--to", "n.t")


def _unchanged(tmp: Path) -> None:
    assert not list(tmp.glob("*.bak"))


def test_symlink_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    real = _env(tmp_path, "A=old.example\n", "real.env")
    link = tmp_path / "link.env"
    link.symlink_to(real)
    rc, _, err = _run(capsys, "--env", str(link), *ARGS, "--apply")
    assert rc == 1 and "symlink" in err and "real path" in err and "link.env" in err
    assert link.is_symlink() and real.read_text() == "A=old.example\n"
    _unchanged(tmp_path)


def test_dangling_symlink_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    link = tmp_path / "link.env"
    link.symlink_to(tmp_path / "gone")
    rc, _, err = _run(capsys, "--env", str(link), *ARGS)
    assert rc == 1 and "symlink" in err


@pytest.mark.parametrize("to", ['x"y', "x'y", "x\\y", "x #y", "x\t#y", "x\ny"])
def test_unsafe_to_refused_up_front(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], to: str
) -> None:
    p = _env(tmp_path, 'A="old.example"\nB=old.example\n')
    before = p.read_bytes()
    rc, _, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", to, "--apply")
    assert rc == 1 and p.read_bytes() == before
    _unchanged(tmp_path)


def test_unsafe_from_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = _env(tmp_path, "A=old.example\n")
    rc, _, _ = _run(capsys, "--env", str(p), "--from", 'a"b', "--to", "c", "--apply")
    assert rc == 1


def test_prewrite_verify_blocks_write_and_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from env_toolkit import replace as rpm

    p = _env(tmp_path, f"A=old.example\nS={CANARY}\n")
    before = p.read_bytes()
    real = rpm.transform

    def bad(*a, **k):  # transformer bug: clobbers untargeted value
        r = real(*a, **k)
        r.new_bytes = r.new_bytes.replace(CANARY.encode(), b"zzz")
        return r

    monkeypatch.setattr(rpm, "transform", bad)
    rc, out, err = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 1 and "pre-write" in err
    assert p.read_bytes() == before
    _unchanged(tmp_path)
    assert CANARY not in out + err and "zzz" not in out + err


def test_postwrite_failure_is_exit3_and_prints_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\nB=1\n")
    real = fsutil.write_secure_bytes

    def corrupt(path: Path, data: bytes, owner=None):
        return real(path, data.replace(b"B=1", b"B=2") if path == p else data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", corrupt)
    rc, out, err = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 3 and str(tmp_path / "t.env.pre-replace.bak") in err


# --- verifier independence (direct unit tests on verifier.verify) ---
def _v(orig: str, out: str, **kw: object) -> list[str]:
    a: dict[str, object] = dict(
        old="old.example", new="n.t", keys=None, include_comments=False, word_boundary=True
    )
    a.update(kw)
    return verifier.verify(orig.encode(), out.encode(), **a)  # type: ignore[arg-type]


def test_verifier_accepts_correct() -> None:
    assert _v("A=old.example # old.example\n", "A=n.t # old.example\n") == []
    assert _v("A=old.example # old.example\n", "A=n.t # n.t\n", include_comments=True) == []


def test_verifier_flags_inline_comment_rewritten_by_default() -> None:
    assert _v("A=old.example # old.example\n", "A=n.t # n.t\n")


def test_verifier_flags_dash_prefix_rewritten() -> None:
    assert _v("A=my-old.example\n", "A=my-n.t\n")
    assert _v("A=my_old.example\n", "A=my_n.t\n")


def test_verifier_flags_escaped_quote_misread() -> None:
    assert _v('A="a\\"old.example"\n', 'A="a\\"old.example"\n')  # value should have changed
    assert _v('A="a\\"old.example"\n', 'A="a\\"n.t"\n') == []


def test_verifier_flags_tab_hash_not_comment_mismatch() -> None:
    assert _v("A=v\t#old.example\n", "A=v\t#n.t\n")


def test_verifier_bom_tail_linecount() -> None:
    assert verifier.verify(b"\xef\xbb\xbfA=1\n", b"A=1\n", "a", "b", None, False, True)
    assert _v("A=1 # c\n", "A=1 # d\n")
    assert _v("A=1\nB=2\n", "A=1\n")


def test_verifier_flags_ambiguous_and_right_boundary_rewrites() -> None:
    assert _v("A=old.exampleops.test\n", "A=n.tops.test\n")
    assert _v("A=old.example.evil.test\n", "A=n.t.evil.test\n")


# --- the same shapes through the CLI ---
def test_cli_escape_inline_comment_dash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = (
        'A="a\\"old.example"\nB=v\t#old.example\nC=x # old.example\n'
        'D=my-old.example\nE=my_old.example\n'
    )
    p = _env(tmp_path, body)
    rc, _, err = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 0, err
    assert p.read_text() == (
        'A="a\\"n.t"\nB=v\t#old.example\nC=x # old.example\nD=my-old.example\nE=my_old.example\n'
    )


# --- right boundary and ambiguity ---
@pytest.mark.parametrize(
    "val",
    [
        "old.exampleops.test",
        "old.example-old",
        "old.example2",
        "my_old.example",
        "old.example.evil.test",
    ],
)
def test_untouched_shapes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], val: str
) -> None:
    p = _env(tmp_path, f"A={val}\nB=old.example\n")
    rc, out, _ = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 0
    assert p.read_text() == f"A={val}\nB=n.t\n"


def test_ambiguous_reported_per_key_names_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=old.example.evil.test\nB=old.example old.example.x\nC=old.example.\n")
    rc, out, _ = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 0
    assert "A: 0 changed, 1 skipped-ambiguous" in out
    assert "B: 1 changed, 1 skipped-ambiguous" in out
    assert "C: 1 changed, 0 skipped-ambiguous" in out  # FQDN trailing dot allowed
    assert "skipped-ambiguous: 2" in out
    assert "evil" not in out


def test_only_ambiguous_is_nothing_to_do(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=old.example.evil.test\n")
    rc, out, _ = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 0 and "nothing to do" in out
    assert "skipped" not in out and "total" not in out  # same output as no match at all
    _unchanged(tmp_path)


def test_no_word_boundary_substring_everything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=old.exampleops.test my_old.example old.example.evil.test\n")
    rc, _, _ = _run(capsys, "--env", str(p), *ARGS, "--no-word-boundary", "--apply")
    assert rc == 0
    assert p.read_text() == "A=n.tops.test my_n.t n.t.evil.test\n"


# --- ownership ---
def test_chown_attempted_when_owner_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "fchown", lambda fd, u, g: calls.append((u, g)))
    t = tmp_path / "f"
    w = fsutil.write_secure_bytes(t, b"x", (os.getuid() + 1, os.getgid()))
    assert calls == [(os.getuid() + 1, os.getgid())] and w is None
    assert stat.S_IMODE(os.stat(t).st_mode) == 0o600


def test_chown_denied_warns_not_silent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def deny(fd: int, u: int, g: int) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "fchown", deny)
    t = tmp_path / "f"
    w = fsutil.write_secure_bytes(t, b"x", (os.getuid() + 1, os.getgid()))
    assert w and "could not set owner" in w and t.read_bytes() == b"x"


def test_cli_warns_on_stderr_and_prints_mode_owner(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    os.chmod(p, 0o640)
    uid, gid = os.getuid(), os.getgid()
    real_stat = os.stat

    class S:
        def __init__(self, st: os.stat_result) -> None:
            self.st_uid, self.st_gid, self.st_mode = uid + 1, gid, st.st_mode

    def fake_stat(path, *a, **k):  # original appears owned by someone else
        st = real_stat(path, *a, **k)
        return S(st) if Path(path) == p and not a else st

    def deny(fd: int, u: int, g: int) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "fchown", deny)
    import env_toolkit.cli as cli

    monkeypatch.setattr(cli.os, "stat", fake_stat)
    rc, out, err = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 0
    assert "WARNING: ownership mismatch" in err
    assert "mode/owner: was 0640" in out and "now 0600" in out
    assert "backed up" in out


# --- usage errors, fsync, backup failure ---
def test_argparse_does_not_echo_typed_args(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=1\n")
    rc, out, err = _run(capsys, "--env", str(p), *ARGS, "--bogus", CANARY)
    assert rc == 2 and CANARY not in out + err


def test_fsync_called(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    n: list[int] = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (n.append(fd), real(fd))[1])
    fsutil.write_secure_bytes(tmp_path / "f", b"x")
    assert len(n) == 2  # temp file + directory


def test_backup_write_failure_is_refusal_no_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    rc, _, err = _run(
        capsys, "--env", str(p), *ARGS, "--backup", str(tmp_path / "nodir" / "b"), "--apply"
    )
    assert rc == 1 and "untouched" in err and p.read_text() == "A=old.example\n"


# ---------------- structure-changing arguments, write failures ----------------
@pytest.mark.parametrize(
    ("body", "to"),
    [
        ("A=foo old.example\n", "#x"),
        ("B=old.example#c\n", "#x"),
        ("B=old.example#c\n", "x "),
        ("B=old.example\n", " x"),
        ("B=old.example\n", "x$y"),
        ("B=old.example\n", "${X}"),
    ],
)
def test_structural_to_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str, to: str
) -> None:
    p = _env(tmp_path, body)
    rc, _, _ = _run(capsys, "--env", str(p), "--from", "old.example", "--to", to, "--apply")
    assert rc == 1 and p.read_text() == body
    _unchanged(tmp_path)


def test_unsafe_from_start_end_ws_dollar(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=x\n")
    for frm in ("#a", " a", "a ", "a$"):
        rc, _, _ = _run(capsys, "--env", str(p), "--from", frm, "--to", "b")
        assert rc == 1


def test_verifier_resplits_result_structure() -> None:
    # result text equals the naive expected text, yet value became a comment
    assert _v("A=foo old.example\n", "A=foo #x\n", new="#x")
    assert _v("B=old.example#c\n", "B=#x#c\n", new="#x")
    assert _v("B=old.example#c\n", "B=x #c\n", new="x ")
    assert _v("A=old.example\n", "A=n.t\n") == []


def test_cli_defense_in_depth_without_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import env_toolkit.cli as cli

    monkeypatch.setattr(cli, "_unsafe", lambda t: False)
    p = _env(tmp_path, "A=foo old.example\n")
    rc, _, err = _run(capsys, "--env", str(p), "--from", "old.example", "--to", "#x", "--apply")
    assert rc == 1 and "pre-write" in err and p.read_text() == "A=foo old.example\n"
    _unchanged(tmp_path)


# symlinks, write failures, owners
def test_relative_symlink_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(tmp_path, "A=old.example\n", "real.env")
    (tmp_path / "link.env").symlink_to("real.env")
    monkeypatch.chdir(tmp_path)
    rc, _, err = _run(capsys, "--env", "link.env", *ARGS, "--apply")
    assert rc == 1 and "symlink" in err
    assert (tmp_path / "link.env").is_symlink()
    _unchanged(tmp_path)


def test_env_write_failure_is_exit3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    real = fsutil.write_secure_bytes

    def fail(path: Path, data: bytes, owner=None):
        if path == p:
            raise OSError(28, "No space left")
        return real(path, data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", fail)
    rc, out, err = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 3 and str(tmp_path / "t.env.pre-replace.bak") in err
    assert p.read_text() == "A=old.example\n"


def test_owner_passed_to_both_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    real = fsutil.write_secure_bytes
    seen: dict[str, object] = {}

    def spy(path: Path, data: bytes, owner=None):
        seen[path.name] = owner
        return real(path, data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", spy)
    rc, _, _ = _run(capsys, "--env", str(p), *ARGS, "--apply")
    want = (os.getuid(), os.getgid())
    assert rc == 0 and seen["t.env"] == want and seen["t.env.pre-replace.bak"] == want


def test_dangling_backup_symlink_needs_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    (tmp_path / "t.env.pre-replace.bak").symlink_to(tmp_path / "gone")
    rc, _, err = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 1 and "exists" in err and p.read_text() == "A=old.example\n"


def test_verifier_eol_check() -> None:
    args = ("old.example", "n.t", None, False, True)
    assert verifier.verify(b"A=old.example\r\n", b"A=n.t\n", *args)
    assert verifier.verify(b"A=old.example\n", b"A=n.t\r\n", *args)


def test_backup_ownership_warning_before_env_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _env(tmp_path, "A=old.example\n")
    real = fsutil.write_secure_bytes

    def spy(path: Path, data: bytes, owner=None):
        if path == p:
            raise OSError(28, "No space left")
        return "fake owner mismatch" if path != p else real(path, data, owner)

    monkeypatch.setattr(fsutil, "write_secure_bytes", spy)
    rc, _, err = _run(capsys, "--env", str(p), *ARGS, "--apply")
    assert rc == 3 and "fake owner mismatch" in err

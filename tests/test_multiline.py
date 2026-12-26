"""Values spanning several lines survive every rewrite; unreadable lines are never dropped."""
from __future__ import annotations

import subprocess
import sys

import pytest

from env_toolkit import cli, fsutil
from env_toolkit.core import cut_off_keys, diff_keys, extract_keys, keys_of, parse_env

PEM = '"-----BEGIN KEY-----\nAAAA\nbGFzdA=\n\n-----END KEY-----"'
ESCAPED = '"ab\\"cd\nef"'
SINGLE = "'one\ntwo # not a comment'"


@pytest.mark.parametrize("value", [PEM, ESCAPED, SINGLE, '"ab\\"cdef"'])
def test_parse_keeps_the_whole_value(value):
    assert parse_env(f"K={value}\nNEXT=1\n") == {"K": value, "NEXT": "1"}


def test_continuation_lines_are_not_key_names():
    text = f"K={PEM}\n"
    assert keys_of(text) == {"K"}
    assert diff_keys(text, "").only_a == ["K"]
    assert extract_keys(text, {"K"}) == {"K": f"K={PEM}"}


@pytest.mark.parametrize("value", [PEM, ESCAPED, SINGLE])
def test_migrate_round_trip(tmp_path, value):
    (tmp_path / ".env.example").write_text("# key\nK=\nHOST=localhost\n")
    (tmp_path / ".env").write_text(f"K={value}\nEXTRA={value}\nHOST=h\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    first = (tmp_path / ".env").read_text()
    assert parse_env(first) == {"K": value, "EXTRA": value, "HOST": "h"}
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply", "--force"]) == 0
    assert (tmp_path / ".env").read_text() == first


@pytest.mark.parametrize(
    "flags", [["--fix-inline"], ["--structure"], ["--fix-inline", "--structure"]]
)
def test_reorg_round_trip(tmp_path, flags):
    structure = tmp_path / "s.env"
    structure.write_text("# one\nA=\n\n# key\nK=\n")
    target = tmp_path / ".env"
    target.write_text(f"K={PEM}\nA=1\n")
    argv = ["reorg", "--target", str(target), "--apply"]
    for flag in flags:
        argv += [flag, str(structure)] if flag == "--structure" else [flag]
    assert cli.main(argv) == 0
    assert parse_env(target.read_text()) == {"A": "1", "K": PEM}
    assert PEM in target.read_text()


@pytest.mark.parametrize(
    "bad",
    ["my.dotted.key=v", "SPACED = v", "-----END KEY-----", 'OPEN="never closed'],
)
@pytest.mark.parametrize("command", ["migrate", "reorg"])
def test_unreadable_lines_stop_the_rewrite(tmp_path, capsys, command, bad):
    (tmp_path / ".env.example").write_text("A=\n")
    target = tmp_path / ".env"
    target.write_text(f"A=1\n{bad}\n")
    before = target.read_bytes()
    if command == "migrate":
        argv = ["migrate", "--dir", str(tmp_path), "--apply"]
    else:
        structure = str(tmp_path / ".env.example")
        argv = ["reorg", "--target", str(target), "--structure", structure, "--apply"]
    assert cli.main(argv) == 1
    assert target.read_bytes() == before
    out = capsys.readouterr()
    assert "line 2" in out.err
    assert bad not in out.out + out.err  # never print file content


def test_bom_is_not_an_unreadable_line(tmp_path):
    (tmp_path / ".env.example").write_text("A=changeme\n")
    (tmp_path / ".env").write_bytes(b"\xef\xbb\xbfA=1\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    assert (tmp_path / ".env").read_text() == "A=1\n"


@pytest.fixture
def local_ssh(monkeypatch):
    def run_python(ssh_host, script):
        r = subprocess.run([sys.executable, "-"], input=script, capture_output=True, text=True)
        return r.returncode == 0, r.stdout, r.stderr

    monkeypatch.setattr(fsutil, "ssh_run_python", run_python)


def _push(tmp_path, local_text, remote_text):
    local, remote = tmp_path / "local.env", tmp_path / "remote.env"
    local.write_text(local_text)
    remote.write_text(remote_text)
    rc = cli.main([
        "push", "--keys", "K", "--local-env", str(local), "--ssh-host", "h",
        "--remote-env", str(remote),
        "--apply",
    ])
    return rc, remote.read_text()


@pytest.mark.parametrize("old", ["x", PEM, SINGLE])
def test_push_round_trip(tmp_path, local_ssh, old):
    rc, out = _push(tmp_path, f"K={ESCAPED}\n", f"A=1\nK={old}\nB=2\n")
    assert rc == 0
    assert out == f"A=1\nK={ESCAPED}\nB=2\n"


@pytest.mark.parametrize(
    "cut", ['K="never closed', "K=-----BEGIN KEY-----\nAA+A\n-----END KEY-----"]
)
def test_push_refuses_a_value_it_would_cut_off(tmp_path, local_ssh, cut):
    rc, out = _push(tmp_path, f"{cut}\n", "K=old\n")
    assert (rc, out) == (1, "K=old\n")
    rc, out = _push(tmp_path, "K=new\n", f"{cut}\n")
    assert (rc, out) == (1, f"{cut}\n")


PEM_ONE_LINE = "K=-----BEGIN X-----\nZmFrZQb64=\n-----END X-----"


@pytest.mark.parametrize(
    "value", ['"{"a":"fake"}"', "'it'\\''s'", '"abc"def', '"foo # bar"']
)
@pytest.mark.parametrize("gap", ["", " "])
def test_migrate_never_cuts_at_the_first_closing_quote(tmp_path, value, gap):
    (tmp_path / ".env.example").write_text("K=\n")
    (tmp_path / ".env").write_text(f"K={gap}{value}\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    assert parse_env((tmp_path / ".env").read_text())["K"] == value


def test_reorg_fix_inline_leaves_a_spaced_quoted_value(tmp_path):
    target = tmp_path / ".env"
    target.write_text('K= "foo  # bar"\n')
    assert cli.main(["reorg", "--target", str(target), "--fix-inline", "--apply"]) == 0
    assert target.read_text() == 'K= "foo  # bar"\n'


@pytest.mark.parametrize("side", ["local", "remote"])
def test_push_refuses_a_one_line_pem_body(tmp_path, local_ssh, side):
    pem, new, old = f"{PEM_ONE_LINE}\n", "K=new\n", "K=old\n"
    local, remote = (pem, old) if side == "local" else (new, pem)
    assert _push(tmp_path, local, remote) == (1, remote)


@pytest.mark.parametrize("apply", [[], ["--apply"]])
def test_refusal_prints_no_piece_of_a_value(tmp_path, capsys, apply):
    (tmp_path / ".env.example").write_text("K=\n")
    (tmp_path / ".env").write_text(f"{PEM_ONE_LINE}\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), *apply]) == 1
    out = capsys.readouterr()
    assert "ZmFrZQb64" not in out.out + out.err


@pytest.mark.parametrize("neighbour", ["export K2", "my.key=1", "my-key=1", "SPACED = v"])
def test_push_accepts_a_complete_value_beside_an_odd_line(tmp_path, local_ssh, neighbour):
    rc, out = _push(tmp_path, f"K=new\n{neighbour}\n", f"K=old\n{neighbour}\n")
    assert (rc, out) == (0, f"K=new\n{neighbour}\n")


def test_migrate_runs_twice_when_the_template_has_an_odd_line(tmp_path):
    (tmp_path / ".env.example").write_text("A=\nexport A\nmy.key=1\n")
    (tmp_path / ".env").write_text("A=1\n")
    for _ in range(2):
        assert cli.main(["migrate", "--dir", str(tmp_path), "--apply", "--force"]) == 0


def test_reorg_ignores_its_backup_and_names_dropped_comments(tmp_path, capsys):
    (tmp_path / "s.env").write_text("A=\n")
    (tmp_path / ".env").write_text("# private note\nA=1\n")
    argv = ["reorg", "--target", str(tmp_path / ".env"), "--apply",
            "--structure", str(tmp_path / "s.env")]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "comment" in out and "line 1" in out and "private note" not in out
    assert ".env.*.bak" in (tmp_path / ".gitignore").read_text()


@pytest.mark.parametrize("command", ["push", "reorg"])
def test_non_utf8_is_refused_not_rewritten(tmp_path, local_ssh, command):
    source = tmp_path / "local.env"
    source.write_bytes(b"K=caf\xe9\n")
    remote = tmp_path / "remote.env"
    remote.write_text("K=good\n")
    if command == "push":
        argv = ["push", "--keys", "K", "--local-env", str(source), "--ssh-host", "h",
                "--remote-env", str(remote), "--apply"]
    else:
        argv = ["reorg", "--target", str(source), "--fix-inline", "--apply"]
    assert cli.main(argv) == 1
    assert source.read_bytes() == b"K=caf\xe9\n"
    assert remote.read_text() == "K=good\n"


WRAPPED_JSON = 'K="{"a": "x",\n"b": "y"}"'


@pytest.mark.parametrize("side", ["local", "remote"])
def test_push_refuses_wrapped_json(tmp_path, local_ssh, side):
    wrapped, new, old = f"{WRAPPED_JSON}\n", "K=new\n", "K=old\n"
    local, remote = (wrapped, old) if side == "local" else (new, wrapped)
    assert _push(tmp_path, local, remote) == (1, remote)


@pytest.mark.parametrize("value", ['"{"c":"a #b"}"', '"ab"#cd"', '"a"b # c"'])
def test_glued_text_is_never_split_at_a_hash(tmp_path, value):
    (tmp_path / ".env.example").write_text(f"K={value}\nJ=\n")
    (tmp_path / ".env").write_text(f"J={value}\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    assert (tmp_path / ".env").read_text() == f"K={value}\nJ={value}\n"


def test_template_pem_placeholder_does_not_split_a_real_pem(tmp_path, capsys):
    (tmp_path / ".env.example").write_text("K=-----BEGIN X-----\nplaceholder\n-----END X-----\n")
    (tmp_path / ".env").write_text(f"{PEM_ONE_LINE}\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 1
    out = capsys.readouterr()
    assert "ZmFrZQb64" not in out.out + out.err
    assert (tmp_path / ".env").read_text() == f"{PEM_ONE_LINE}\n"


@pytest.mark.parametrize("command", ["migrate", "reorg"])
def test_dropped_inline_comments_are_named(tmp_path, capsys, command):
    (tmp_path / ".env.example").write_text("A=\n")
    (tmp_path / ".env").write_text("A=1  # private note\n# other note\n")
    if command == "migrate":
        argv = ["migrate", "--dir", str(tmp_path)]
    else:
        argv = ["reorg", "--target", str(tmp_path / ".env"), "--fix-inline",
                "--structure", str(tmp_path / ".env.example")]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "line 1, line 2" in out and "note" not in out


def test_unfilled_quoted_pem_placeholder_is_readable(tmp_path):
    line = 'K="-----BEGIN PRIVATE ' 'KEY-----..."\n'
    (tmp_path / ".env.example").write_text(line)
    (tmp_path / ".env").write_text(line)
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    assert (tmp_path / ".env").read_text() == line


@pytest.mark.parametrize("tail", ["Ab-cd_efgh=", "Ab.cd_efgh==", "abcdEFGH=="])
@pytest.mark.parametrize("side", ["local", "remote"])
def test_push_refuses_a_value_wrapped_onto_an_equals_line(tmp_path, local_ssh, side, tail):
    wrapped = f"K=abcd\n{tail}\n"
    local, remote = (wrapped, "K=old\n") if side == "local" else ("K=new\n", wrapped)
    assert _push(tmp_path, local, remote) == (1, remote)


def _push_bytes(tmp_path, local_bytes, remote_bytes):
    local, remote = tmp_path / "local.env", tmp_path / "remote.env"
    local.write_bytes(local_bytes)
    remote.write_bytes(remote_bytes)
    rc = cli.main(["push", "--keys", "K", "--local-env", str(local), "--ssh-host", "h",
                   "--remote-env", str(remote), "--apply"])
    return rc, remote.read_bytes()


@pytest.mark.parametrize("ch", ["\u2028", "\x85", "\x0c", "\x0b", "\x1c"], ids=ascii)
def test_push_leaves_odd_separators_alone(tmp_path, local_ssh, ch):
    rest = f'Q="a{ch}b"\nR=c{ch}d\n'.encode()
    assert _push_bytes(tmp_path, b"K=new\n", b"K=old\n" + rest) == (0, b"K=new\n" + rest)


@pytest.mark.parametrize(
    "before, after",
    [
        (b'K=old\r\nQ="x\r\ny"\r\n', b'K=new\r\nQ="x\r\ny"\r\n'),
        (b"Z=1\r\n", b"Z=1\r\nK=new\r\n"),
        (b"A=1\r\nK=old\nB=2\r\n", b"A=1\r\nK=new\nB=2\r\n"),
        (b"A=1\rK=old\rB=2\r", b"A=1\rK=new\rB=2\r"),
        (b"A=1\nK=old", b"A=1\nK=new"),
        (b"A=1", b"A=1\nK=new\n"),
        (b"\xef\xbb\xbfK=old\nZ=1\n", b"\xef\xbb\xbfK=new\nZ=1\n"),
    ],
    ids=[
        "crlf", "crlf-append", "mixed", "bare-cr", "no-final-newline", "append-unterminated",
        "bom",
    ],
)
def test_push_leaves_other_remote_bytes_alone(tmp_path, local_ssh, before, after):
    assert _push_bytes(tmp_path, b"K=new\n", before) == (0, after)


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"], ids=["plain", "bom"])
def test_migrate_keeps_crlf_and_backs_up_bytes(tmp_path, bom):
    old = bom + b'A=1\r\nQ="x\r\ny"\r\nEXTRA=a\xe2\x80\xa8b\r\n'
    (tmp_path / ".env.example").write_bytes(b"# doc\nA=\nQ=\n")
    (tmp_path / ".env").write_bytes(old)
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    assert (tmp_path / "migrate.env").read_bytes() == old
    new = (tmp_path / ".env").read_bytes()
    assert new.startswith(b'# doc\r\nA=1\r\nQ="x\r\ny"\r\n')
    assert b"EXTRA=a\xe2\x80\xa8b\r\n" in new
    assert new.count(b"\n") == new.count(b"\r\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply", "--force"]) == 0
    assert (tmp_path / ".env").read_bytes() == new


def test_migrate_keeps_lf_when_only_the_template_is_crlf(tmp_path):
    (tmp_path / ".env.example").write_bytes(b"# doc\r\nA=\r\n")
    (tmp_path / ".env").write_bytes(b"A=1\n")
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    assert (tmp_path / ".env").read_bytes() == b"# doc\nA=1\n"


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"], ids=["plain", "bom"])
@pytest.mark.parametrize("flags", [["--fix-inline"], ["--structure"]], ids=" ".join)
def test_reorg_keeps_crlf_and_bom(tmp_path, bom, flags):
    structure = tmp_path / "s.env"
    structure.write_bytes(b"A=\r\nQ=\r\n")
    target = tmp_path / ".env"
    old = bom + b'A=1\r\nQ="x\r\ny\xe2\x80\xa8z"\r\n'
    target.write_bytes(old)
    argv = ["reorg", "--target", str(target), "--apply", *flags]
    if flags == ["--structure"]:
        argv.append(str(structure))
    assert cli.main(argv) == 0
    assert target.read_bytes() == old
    assert (tmp_path / ".env.bak").read_bytes() == old


def test_reorg_adds_crlf_lines_to_a_crlf_file(tmp_path):
    target = tmp_path / ".env"
    target.write_bytes(b"A=1  # c\r\n")
    assert cli.main(["reorg", "--target", str(target), "--fix-inline", "--apply"]) == 0
    assert target.read_bytes() == b"# c\r\nA=1\r\n"


@pytest.mark.parametrize("apply", [[], ["--apply"]])
def test_reorg_refuses_a_non_utf8_structure_file(tmp_path, capsys, apply):
    structure = tmp_path / "s.env"
    structure.write_bytes(b"# caf\xe9\nA=\n")
    target = tmp_path / ".env"
    target.write_bytes(b"A=1\n")
    assert cli.main(["reorg", "--target", str(target), "--structure", str(structure), *apply]) == 1
    assert target.read_bytes() == b"A=1\n"
    assert not (tmp_path / ".env.bak").exists()
    out = capsys.readouterr()
    assert "s.env" in out.err and "UTF-8" in out.err


def _migrate_twice(tmp_path, template: str, env: str) -> tuple[str, str]:
    (tmp_path / ".env.example").write_text(template)
    (tmp_path / ".env").write_text(env)
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 0
    first = (tmp_path / ".env").read_text()
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply", "--force"]) == 0
    return first, (tmp_path / ".env").read_text()


def test_second_migrate_does_not_repeat_a_comment(tmp_path):
    first, second = _migrate_twice(tmp_path, "K=x  # JSON config\n", 'K="{"a":"b"}"\n')
    assert first == second == 'K="{"a":"b"}"  # JSON config\n'


def test_second_reorg_accepts_an_odd_structure_line(tmp_path):
    structure, target = tmp_path / "s.env", tmp_path / ".env"
    structure.write_text("export Q\nA=\n")
    target.write_text("A=1\n")
    argv = ["reorg", "--target", str(target), "--structure", str(structure), "--apply", "--force"]
    assert cli.main(argv) == 0
    assert cli.main(argv) == 0
    assert target.read_text() == "export Q\nA=1\n"


def test_a_repeated_dropped_comment_is_reported(tmp_path, capsys):
    (tmp_path / ".env.example").write_text("# same\nA=\n")
    (tmp_path / ".env").write_text("# same\nA=1\n# same\nB=2\n")
    assert cli.main(["migrate", "--dir", str(tmp_path)]) == 0
    assert "comments NOT carried over (kept in migrate.env only): line 3" in capsys.readouterr().out


@pytest.mark.parametrize(
    "placeholder",
    [
        "-----BEGIN PRIVATE " "KEY-----...",
        "-----BEGIN PRIVATE " "KEY-----\u2026  # paste here",
        "-----BEGIN PRIVATE " "KEY-----",
    ],
)
def test_unfilled_unquoted_pem_placeholder_is_accepted(tmp_path, placeholder):
    text = f"K={placeholder}\n\n# next\nZ=1\n"
    first, second = _migrate_twice(tmp_path, text, text)
    assert first == second == text
    assert cut_off_keys(text) == set()


@pytest.mark.parametrize(
    "after",
    ["MIIBfake\nZ=1\n", "ZmFrZQ=\n", "ZmFrZQ==\n", "\nMIIBfake\n", "Proc-Type: 4\n", ""],
)
def test_pem_header_with_a_body_or_nothing_after_it(after):
    text = "K=-----BEGIN PRIVATE " f"KEY-----\n{after}"
    assert cut_off_keys(text) == ({"K"} if after else set())


@pytest.mark.parametrize("after", ["set +a", "set -a", "[section]", "2FA_KEY=1"])
def test_push_is_not_blocked_by_a_line_after_a_value(after):
    assert cut_off_keys(f"K=v\n{after}\n") == set()


@pytest.mark.parametrize("after", ["[1,2],", "2abc=", "setting"])
def test_push_still_refuses_a_value_continued_on_the_next_line(after):
    assert cut_off_keys(f"K={{\n{after}\n") == {"K"}

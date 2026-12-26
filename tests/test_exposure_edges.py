"""Wrapped values, PEM bodies and echoed values never reach the output. Dummy values; ssh runs
locally."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from env_toolkit import cli, fsutil
from env_toolkit.core import keys_of, unreadable_lines

W64 = "Qx7" * 21 + "Q"  # 64 dummy base64 characters, mixed case
W76 = "Qx7" * 25 + "Q"
TAIL = "FAKEtail"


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
    rc = cli.main(["push", "--keys", "K", "--local-env", str(local), "--ssh-host", "h",
                   "--remote-env", str(remote), "--apply"])
    return rc, remote.read_text()


def _names_printed(tmp_path, capsys, text):
    """Everything `diff` and `report --json` print for `text`."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text(text)
    b.write_text("")
    assert cli.main(["diff", str(a), str(b)]) == 0
    assert cli.main(["report", "--json", str(a)]) == 0
    return capsys.readouterr().out


# PEM body lines
@pytest.mark.parametrize("text", [
    f"# K=-----BEGIN X-----\nMIIfake+/x\n{TAIL}abc=\n-----END X-----\n",
    f"K = -----BEGIN X-----\n{TAIL}abc=\n-----END X-----\n",
    f"my.key=-----BEGIN X-----\n{TAIL}abc=\n-----END X-----\n",
    f"K: -----BEGIN X-----\n{TAIL}abc=\n-----END X-----\n",
    f'K=\n"-----BEGIN X-----\n{TAIL}abc=\n-----END X-----"\n',
    "K=-----BEGIN C-----\nMIIfake\n-----END C----------BEGIN P-----\n"
    f"{TAIL}abc=\n-----END P-----\n",
    f"K = -----BEGIN X-----\n{TAIL}abc=\n",
], ids=["commented", "spaced", "dotted", "colon", "own-quote", "end-begin", "no-end"])
def test_pem_body_is_never_a_key_name(tmp_path, capsys, text):
    assert TAIL not in _names_printed(tmp_path, capsys, text)


def test_commented_header_without_end_hides_nothing(tmp_path, capsys):
    text = "# K=-----BEGIN X-----\nAbcd=\n"
    assert "Abcd" in _names_printed(tmp_path, capsys, text)


# A padded tail below a header-less wrapped value
WRAPPED = [
    f"K={W64}\n{TAIL}abc=\n",
    f"K={W76}\n{TAIL}abc=\n",
    f"K={W64}\n{TAIL}ab==\n",
    f"K={W64}\n{W64}\n{TAIL}abc=\n",
    f"K={W64}\n{W64}\n{TAIL}ab==\n",
]
IDS = ["64", "76", "double-pad", "three-lines", "three-lines-double-pad"]


@pytest.mark.parametrize("side", ["local", "remote"])
@pytest.mark.parametrize("wrapped", WRAPPED, ids=IDS)
def test_push_refuses_a_wrapped_tail(tmp_path, local_ssh, side, wrapped):
    local, remote = (wrapped, "K=old\n") if side == "local" else ("K=new\n", wrapped)
    assert _push(tmp_path, local, remote) == (1, remote)


@pytest.mark.parametrize("command", ["migrate", "reorg"])
@pytest.mark.parametrize("wrapped", WRAPPED, ids=IDS)
def test_rewrite_refuses_a_wrapped_tail(tmp_path, capsys, command, wrapped):
    (tmp_path / ".env.example").write_text("K=\nZ=\n")
    target = tmp_path / ".env"
    target.write_text(wrapped + "Z=1\n")
    if command == "migrate":
        argv = ["migrate", "--dir", str(tmp_path), "--apply"]
    else:
        argv = ["reorg", "--target", str(target), "--structure",
                str(tmp_path / ".env.example"), "--apply"]
    assert cli.main(argv) == 1
    assert target.read_text() == wrapped + "Z=1\n"
    out, err = capsys.readouterr()
    assert TAIL not in out + err


@pytest.mark.parametrize("wrapped", WRAPPED, ids=IDS)
def test_wrapped_tail_is_not_a_key_name(tmp_path, capsys, wrapped):
    assert TAIL not in _names_printed(tmp_path, capsys, wrapped)


# migrate: a blank name that is not upper-case is unclear. push: below an
# unquoted value only a blank upper-case name with `_` is clear.
@pytest.mark.parametrize(("text", "migrate", "push"), [
    (f"K={W64}\nFOO=\n", 0, 1),
    (f"K={W64}\nAPI_KEY=\n", 0, 0),
    (f"K={W64}\nsmtpHost=\n", 1, 1),
    (f"K={W64}\n\nurl=\n", 1, 1),
    (f"K={'a1' * 32}\nurl=\n", 1, 1),
    (f"K=\"{W64}\"\nurl=\n", 1, 0),
    ("K=short\nurl=\n", 1, 1),
    ("K=\nFOO=\n", 0, 1),
])
def test_blank_key_under_a_value_is_refused_by_its_name(tmp_path, local_ssh, text, migrate, push):
    (tmp_path / ".env.example").write_text("K=\n")
    (tmp_path / ".env").write_text(text)
    assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == migrate
    assert _push(tmp_path, text, "K=old\n")[0] == push


@pytest.mark.parametrize("command", ["migrate", "reorg"])
def test_blank_key_the_template_declares_is_not_refused(tmp_path, command):
    (tmp_path / ".env.example").write_text("K=\nurl=\n")
    target = tmp_path / ".env"
    target.write_text(f"K={W64}\nurl=\n")
    if command == "migrate":
        argv = ["migrate", "--dir", str(tmp_path), "--apply"]
    else:
        argv = ["reorg", "--target", str(target), "--structure",
                str(tmp_path / ".env.example"), "--apply"]
    assert cli.main(argv) == 0
    assert target.read_text() == f"K={W64}\nurl=\n"


# Spaced and dotted blank keys below a value
@pytest.mark.parametrize("side", ["local", "remote"])
@pytest.mark.parametrize("nxt", ["FOO =", "my.key=", "my-key =", "spring.datasource.password="])
def test_push_accepts_a_value_above_a_spaced_or_dotted_blank(tmp_path, local_ssh, side, nxt):
    text = f"K=v1\n{nxt}\n"
    local, remote = (text, "K=old\n") if side == "local" else ("K=new\n", text)
    assert _push(tmp_path, local, remote)[0] == 0


@pytest.mark.parametrize("nxt", ["my-key=", "my.key==", "FOO =="])
def test_push_still_refuses_an_ambiguous_tail(tmp_path, local_ssh, nxt):
    assert _push(tmp_path, f"K=v1\n{nxt}\n", "K=old\n") == (1, "K=old\n")


# Values echoed back by the remote
@pytest.mark.parametrize("stream", ["stderr", "stdout"])
@pytest.mark.parametrize("value", ["dummy-s3cret-value", "'dummy-s3cret-value'", "dummy-é-s3cret"])
def test_push_never_prints_an_echoed_value(tmp_path, monkeypatch, capsys, stream, value):
    def echoing(ssh_host, script):
        echoed = "unknown command: " + next(
            line for line in script.splitlines() if line.startswith("wanted = ")
        )[:60]
        if stream == "stderr":
            return False, "", echoed
        return True, echoed + "\n", ""

    monkeypatch.setattr(fsutil, "ssh_run_python", echoing)
    _push(tmp_path, f"K={value}\n", "K=old\n")
    out, err = capsys.readouterr()
    assert "s3cr" not in out + err
    assert "withheld" in out + err


# Values that are escaped differently by the script, repr(), ascii() and JSON. No piece of 6
# characters is free of a quote, backslash or non-ASCII character. (env line, value)
ESCAPED = {
    "apostrophe": ('K="Fk\'Pq\'Zt"', "Fk'Pq'Zt"),
    "apostrophe-short": ('K="Fk\'Z"', "Fk'Z"),
    "double-quote": ("K='Fk\"Pq\"Zt'", 'Fk"Pq"Zt'),
    "both-quotes": ('K=Fk\'Pq"Zt\'Wv"Bn', 'Fk\'Pq"Zt\'Wv"Bn'),
    "backslash": ("K='Fk\\Pq\\Zt'", "Fk\\Pq\\Zt"),
    "double-backslash": ("K='Fk\\\\Pq\\\\Zt'", "Fk\\\\Pq\\\\Zt"),
    "backslash-apostrophe": ('K="Fk\\Pq\'Zt\\Wv"', "Fk\\Pq'Zt\\Wv"),
    "non-ascii": ('K="Fké€Zt😀Wv"', "Fké€Zt😀Wv"),
    "non-ascii-apostrophe": ('K="Fké\'Pqü\'Zt"', "Fké'Pqü'Zt"),
    "tab-apostrophe": ('K="Fk\tPq\'Zt"', "Fk\tPq'Zt"),
}
ECHOES = {
    "raw": lambda line, value: value,
    "raw-line": lambda line, value: line,
    "script": lambda line, value: f"wanted = {ascii({'K': line})}",
    "repr-dict": lambda line, value: repr({"K": line}),
    "ascii-value": lambda line, value: ascii(value),
    "repr-value": lambda line, value: repr(value),
    "ascii-twice": lambda line, value: ascii(ascii({"K": line})),
    "json": lambda line, value: json.dumps(value),
    "json-utf8": lambda line, value: json.dumps(value, ensure_ascii=False),
    "backslashreplace": lambda line, value: value.encode("ascii", "backslashreplace").decode(),
}


@pytest.mark.parametrize("echo", ECHOES)
@pytest.mark.parametrize("case", ESCAPED)
def test_echo_guard_sees_every_escaping(case, echo):
    line, value = ESCAPED[case]
    assert cli._echoes("unknown command: " + ECHOES[echo](line, value), {"K": line})


@pytest.mark.parametrize("stream", ["stderr", "stdout"])
@pytest.mark.parametrize("case", ESCAPED)
def test_push_withholds_an_echoed_script_line(tmp_path, monkeypatch, capsys, stream, case):
    said = []

    def echoing(ssh_host, script):
        said.append(next(x for x in script.splitlines() if x.startswith("wanted = ")))
        if stream == "stderr":
            return False, "", said[0]
        return True, said[0] + "\n", ""

    monkeypatch.setattr(fsutil, "ssh_run_python", echoing)
    _push(tmp_path, ESCAPED[case][0] + "\n", "K=old\n")
    out, err = capsys.readouterr()
    assert said[0] not in out + err
    assert "withheld" in out + err


@pytest.mark.parametrize("case", ESCAPED)
def test_echo_guard_passes_an_ordinary_error(case):
    said = "ssh: connect to host h port 22: Connection refused"
    assert not cli._echoes(said, {"K": ESCAPED[case][0]})


def test_push_still_prints_an_ordinary_remote_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fsutil, "ssh_run_python", lambda h, s: (False, "", "Connection refused"))
    _push(tmp_path, "K=dummy-s3cret-value\n", "K=old\n")
    assert "Connection refused" in capsys.readouterr().err


# Renames
def _migrate_renamed(tmp_path, env_text):
    (tmp_path / ".env.example").write_text("NEW=\n")
    (tmp_path / ".env").write_text(env_text)
    assert cli.main(["migrate", "--dir", str(tmp_path), "--renames", "OLD=NEW", "--apply"]) == 0
    return (tmp_path / ".env").read_text()


@pytest.mark.parametrize("new", ['""', "''", "changeme", ""])
def test_rename_replaces_a_placeholder(tmp_path, new):
    assert _migrate_renamed(tmp_path, f"OLD=real1\nNEW={new}\n") == "NEW=real1\n"


def test_rename_names_a_dropped_value(tmp_path, capsys):
    assert _migrate_renamed(tmp_path, "OLD=real1\nNEW=real2\n") == "NEW=real2\n"
    out = capsys.readouterr().out
    assert "NOT carried over" in out and "OLD" in out and "real" not in out


def test_rename_keeps_a_deliberate_none_over_a_blank(tmp_path):
    from env_toolkit.core import apply_renames

    assert apply_renames({"OLD": "", "NEW": "none"}, {"OLD": "NEW"}) == ({"NEW": "none"}, [])


# A .gitignore that is not UTF-8
@pytest.mark.parametrize("command", ["migrate", "reorg", "replace"])
def test_non_utf8_gitignore_is_appended_to(tmp_path, command):
    (tmp_path / ".gitignore").write_bytes(b"caf\xe9\n")
    (tmp_path / ".env.example").write_text("A=\n")
    env = tmp_path / ".env"
    env.write_text("A=old\n")
    argv = {
        "migrate": ["migrate", "--dir", str(tmp_path)],
        "reorg": ["reorg", "--target", str(env), "--fix-inline"],
        "replace": ["replace", "--env", str(env), "--from", "old", "--to", "new"],
    }[command]
    assert cli.main([*argv, "--apply"]) == 0
    assert (tmp_path / ".gitignore").read_bytes().startswith(b"caf\xe9\n")


@pytest.mark.parametrize("closing", [
    'KEY="-----BEGIN X-----\\nQUJD\\n-----END X-----"',
    "# ends with -----END X-----, see docs",
])
def test_comment_mentioning_a_header_hides_no_real_key(closing):
    text = f"# paste from -----BEGIN X----- here\nFIRST=1\nSECOND=2\n{closing}\nLAST=3\n"
    expected = {"FIRST", "SECOND", "LAST"} | ({"KEY"} if closing.startswith("KEY") else set())
    assert keys_of(text) == expected


@pytest.mark.parametrize("first", ["K = ", "my.key=", "K: ", "# K=", '"'])
def test_wrapped_tail_is_found_below_any_spelling_of_the_first_line(first):
    text = f"{first}{W64}\nFAKEtai=\n"
    assert 2 in unreadable_lines(text)
    assert "FAKEtai" not in keys_of(text)


@pytest.mark.parametrize("first", ["export K=", "# export K="])
@pytest.mark.parametrize("tail", ["FAKEtai=", "FAKEta=="])
def test_wrapped_tail_is_found_below_an_export_line(first, tail):
    text = f"{first}{W64}\n{tail}\n"
    assert 2 in unreadable_lines(text)
    assert tail.rstrip("=") not in keys_of(text)


def test_blank_key_below_a_quoted_multiline_value_stays_a_key():
    text = f'K="{W64}\nmore"\nurl=\n'
    assert keys_of(text) == {"K", "url"}
    assert unreadable_lines(text) == []


def test_pem_header_with_a_note_and_a_commented_end_prints_no_body(tmp_path, capsys):
    text = f"K=-----BEGIN X----- # note\nMIIfake\n{TAIL}abc=\n# -----END X-----\n"
    assert TAIL not in _names_printed(tmp_path, capsys, text)


def test_pem_placeholder_with_a_note_hides_no_blank_key():
    assert keys_of("K=-----BEGIN X----- # fill me\nurl=\n") == {"K", "url"}

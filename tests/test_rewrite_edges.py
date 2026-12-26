"""Rewrites keep odd lines, PEM blocks, comments and renames intact. Dummy values; ssh runs
locally."""
from __future__ import annotations

import subprocess
import sys

import pytest

from env_toolkit import cli, fsutil
from env_toolkit.core import apply_renames, cut_off_keys, keys_of, rebuild_env

W64 = "Qx7" * 21 + "Q"  # 64 dummy base64 characters, mixed case


@pytest.fixture
def local_ssh(monkeypatch):
    def run_python(ssh_host, script):
        r = subprocess.run([sys.executable, "-"], input=script, capture_output=True, text=True)
        return r.returncode == 0, r.stdout, r.stderr

    monkeypatch.setattr(fsutil, "ssh_run_python", run_python)


def _reorg(tmp_path, structure_text, target_text, *extra):
    structure, target = tmp_path / "s.env", tmp_path / ".env"
    structure.write_text(structure_text)
    target.write_text(target_text)
    rc = cli.main(["reorg", "--target", str(target), "--structure", str(structure),
                   "--apply", *extra])
    return rc, target.read_text()


# Odd lines stay where they are
@pytest.mark.parametrize("text", [
    "set -a\nA=1\nB=2\nset +a\n",
    "set -a\nA=1\nset +a\n\nset -a\nB=2\nset +a\n",
    "Z=1\nexport Q\nA=1\n",
])
def test_reorg_keeps_odd_lines_in_place(tmp_path, text):
    assert _reorg(tmp_path, text, text) == (0, text)


def test_reorg_still_reorders_between_odd_lines(tmp_path):
    rc, out = _reorg(tmp_path, "set -a\nA=\nB=\nC=\nset +a\n", "set -a\nA=1\nC=3\nB=2\nset +a\n")
    # B is no neighbour of either odd line before or after.
    assert (rc, out) == (1, "set -a\nA=1\nC=3\nB=2\nset +a\n")
    rc, out = _reorg(tmp_path, "set -a\nA=\nB=\nC=\nD=\nset +a\n",
                     "set -a\nA=1\nC=3\nB=2\nD=4\nset +a\n", "--force")
    assert (rc, out) == (0, "set -a\nA=1\nB=2\nC=3\nD=4\nset +a\n")


@pytest.mark.parametrize("target", [
    'Z=1\nK={\n"a": 1,\n"b": 2\n}\n',
    f"K={W64}\n{W64}\n{W64}\nQx7Q\nZ=1\n",
])
def test_reorg_refuses_a_multi_line_value(tmp_path, capsys, target):
    assert _reorg(tmp_path, target, target) == (1, target)
    out, err = capsys.readouterr()
    assert "line " in err and '"a"' not in out + err and W64 not in out + err


@pytest.mark.parametrize(("structure", "target"), [
    # a target-only key inside the exported region, next to `set +a` and not
    ("set -a\nA=\nset +a\n", "set -a\nA=1\nNEW=2\nset +a\n"),
    ("set -a\nA=\nB=\nset +a\n\nC=\n", "set -a\nA=1\nNEW=2\nB=3\nset +a\n\nC=4\n"),
    # a key that the structure moves across an odd line
    ("set -a\nA=\nC=\nB=\nset +a\n\nD=\n", "set -a\nA=1\nC=2\nset +a\n\nB=3\nD=4\n"),
    # odd lines the structure has in another order
    ("set +a\nA=\nset -a\n", "set -a\nA=1\nset +a\n"),
])
def test_reorg_refuses_to_move_an_odd_line(tmp_path, capsys, structure, target):
    assert _reorg(tmp_path, structure, target) == (1, target)
    assert "line " in capsys.readouterr().err


def test_reorg_fix_inline_beside_an_odd_line(tmp_path):
    rc, out = _reorg(tmp_path, "set -a\nA=\nset +a\n", "set -a\nA=1 # c\nset +a\n", "--fix-inline")
    assert (rc, out) == (0, "set -a\nA=1\nset +a\n")


# PEM headers, and names with `_`
@pytest.mark.parametrize("between", ["# c", "FOO=bar", "FOO_BAR="])
def test_pem_header_with_an_end_line_below_is_cut_off(tmp_path, local_ssh, between):
    text = f"K=-----BEGIN X-----\n{between}\nMIIfake\n-----END X-----\n"
    assert "K" in cut_off_keys(text)
    local, remote = tmp_path / "l.env", tmp_path / "r.env"
    local.write_text("K=new\n")
    remote.write_text(text)
    assert cli.main(["push", "--keys", "K", "--local-env", str(local), "--ssh-host", "h",
                     "--remote-env", str(remote), "--apply"]) == 1
    assert remote.read_text() == text


@pytest.mark.parametrize("after", [
    "FOO_BAR=\n",
    "# c\nZ=1\nJ=-----BEGIN X-----\nMIIfake\n-----END X-----\n",
])
def test_unfilled_pem_header_is_accepted(after):
    assert "K" not in cut_off_keys(f"K=-----BEGIN X-----\n{after}")


# Comments touching a value
@pytest.mark.parametrize("old", ["real", "", "none"])
def test_touching_template_comment_does_not_change_the_value(old):
    text, _ = rebuild_env('K="x"#c\n', {"K": old})
    assert text == f"K={old} #c\n"


def test_touching_comment_stays_touching_a_quoted_value():
    assert rebuild_env('K="x"#c\n', {"K": '"real"'})[0] == 'K="real"#c\n'


# PEM markers inside comments
@pytest.mark.parametrize("first", [
    "K=-----BEGIN X-----...",
    "K=  # paste -----BEGIN X----- here",
])
def test_end_marker_in_a_comment_hides_no_real_key(first):
    text = f"{first}\nFIRST=1\nSECOND=2\n# then -----END X-----\nLAST=3\n"
    assert keys_of(text) == {"K", "FIRST", "SECOND", "LAST"}


# Placeholder values under renamed keys
def test_placeholder_old_key_keeps_a_blank_new_key():
    assert apply_renames({"OLD": "changeme", "NEW": ""}, {"OLD": "NEW"}) == ({"NEW": ""}, [])


# Unwritable link targets and backups
@pytest.mark.parametrize("folder", ["missing", "read-only"])
def test_migrate_reports_an_unwritable_link_target(tmp_path, capsys, folder):
    other = tmp_path / "other"
    (tmp_path / ".env.example").write_text("A=\n")
    if folder == "read-only":
        other.mkdir()
        (other / "real.env").write_text("A=FAKEdummy\n")
        other.chmod(0o500)
    (tmp_path / ".env").symlink_to(other / "real.env")
    try:
        assert cli.main(["migrate", "--dir", str(tmp_path), "--apply"]) == 1
    finally:
        if other.is_dir():
            other.chmod(0o700)
    out, err = capsys.readouterr()
    assert "ERROR: cannot write .env" in err and "FAKEdummy" not in out + err
    assert ("--force" in err) == (folder == "read-only")


def test_reorg_refuses_when_the_backup_is_the_target(tmp_path):
    bak = tmp_path / ".env.bak"
    bak.write_text("A=1 # c\n")
    (tmp_path / ".env").symlink_to(bak)
    argv = ["reorg", "--target", str(tmp_path / ".env"), "--fix-inline", "--apply", "--force"]
    assert cli.main(argv) == 1
    assert bak.read_text() == "A=1 # c\n"


@pytest.mark.parametrize("target_text", ["B=2\nK=real\n", "B=2\n"], ids=["set", "absent"])
def test_reorg_refuses_a_structure_value_it_cannot_read_whole(tmp_path, capsys, target_text):
    rc, after = _reorg(tmp_path, 'K={\n"a": FAKEdummy\n}\nB=1\n', target_text)
    out, err = capsys.readouterr()
    assert (rc, after) == (1, target_text)
    assert "line 1" in err and "s.env" in err and "FAKEdummy" not in out + err
    assert not (tmp_path / ".env.bak").exists()


def test_a_dropped_old_key_is_named_when_an_unrelated_key_holds_its_value():
    old = {"OLD": "real1", "NEW": "real2", "OTHER": "real1"}
    assert rebuild_env("NEW=\nOTHER=\n", old, renames={"OLD": "NEW"})[1].dropped == ["OLD"]


@pytest.mark.parametrize("old", [
    {"OLD": "real1", "NEW": "real1"},
    {"OLD": "real1"},
], ids=["same-value", "chain"])
def test_an_old_key_whose_value_sits_under_a_rename_target_is_not_named(old):
    renames = {"OLD": "NEW", "NEW": "LATER"}
    assert "OLD" not in rebuild_env("LATER=\n", old, renames=renames)[1].dropped


@pytest.mark.parametrize("value", [
    f"{W64}\nFAKEtail==\n",
    f"{'Qx7' * 25}Q\nFAKEtail==\n",
    f"{W64}\nFAKEtai=\n",
    "FAKEshort\nFAKEtail==\n",
], ids=["64", "76", "single-pad", "short"])
def test_reorg_refuses_a_wrapped_value_in_the_structure(tmp_path, capsys, value):
    rc, after = _reorg(tmp_path, f"K={value}B=1\n", "B=2\n")
    out, err = capsys.readouterr()
    assert (rc, after) == (1, "B=2\n")
    assert "s.env" in err and "FAKE" not in out + err


def test_reorg_takes_a_blank_structure_key_the_target_sets(tmp_path):
    rc, after = _reorg(tmp_path, f"K={W64}\nurl=\n", "url=x\nK=y\n")
    assert (rc, after) == (0, "K=y\nurl=x\n")


@pytest.mark.parametrize(("old", "renames", "dropped"), [
    ({"OLD": "x", "NEW": "y", "BAR": "x"}, {"OLD": "NEW", "FOO": "BAR"}, ["OLD"]),
    ({"A": "true", "B": "false", "C": "false", "D": "true"}, {"A": "B", "C": "D"}, ["A", "C"]),
], ids=["other-pair-target", "both-set"])
def test_each_rename_is_judged_by_its_own_targets(old, renames, dropped):
    assert rebuild_env("B=\nD=\n", old, renames=renames)[1].dropped == dropped

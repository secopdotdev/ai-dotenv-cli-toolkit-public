"""Hermetic tests for the migration engine (core.py). No filesystem, no network."""
from __future__ import annotations

import pytest

from env_toolkit import cli
from env_toolkit.core import (
    analyze_structure,
    apply_renames,
    diff_keys,
    extract_keys,
    fix_inline_comments,
    has_inline_comment,
    is_placeholder,
    keys_of,
    parse_blocks,
    parse_env,
    rebuild_env,
    render_blocks,
    reorder,
    split_inline_comment,
    split_value,
    unquote,
    value_shape,
)


def test_split_value_plain() -> None:
    assert split_value("hello") == ("hello", "")


def test_split_value_inline_comment() -> None:
    assert split_value("hello   # a note") == ("hello", "   # a note")


def test_split_value_quoted_with_comment() -> None:
    assert split_value('"a # b" # note') == ('"a # b"', " # note")


def test_split_value_hash_without_space_is_value() -> None:
    # A '#' with no preceding space is part of the value (e.g. a URL fragment).
    assert split_value("a#b") == ("a#b", "")


def test_parse_env_basic() -> None:
    text = "A=1\n# comment\nB=two words\nexport C=3\n\nA=override\n"
    assert parse_env(text) == {"A": "override", "B": "two words", "C": "3"}


def test_parse_env_strips_inline_comment() -> None:
    assert parse_env("K=v   # trailing")["K"] == "v"


def test_is_placeholder() -> None:
    for v in ["", "changeme", "your-tenant-id", "<fill-in>", "you@yourdomain.com",
              "your-tailnet.ts.net", "TODO", '""']:
        assert is_placeholder(v), v
    for v in ["real-value", "abc123", "192.0.2.5", "s3cr3t!"]:
        assert not is_placeholder(v), v


def test_rebuild_carries_over_value() -> None:
    template = "# API key\nAPI_KEY=\nHOST=localhost\n"
    old = {"API_KEY": "real-secret", "HOST": "prod.example"}
    text, rep = rebuild_env(template, old)
    assert "API_KEY=real-secret" in text
    assert "HOST=prod.example" in text
    assert set(rep.carried_over) == {"API_KEY", "HOST"}
    assert rep.missing == []


def test_rebuild_preserves_comments_and_inline() -> None:
    template = "# top doc\nTOKEN=   # where to get it\n"
    text, _ = rebuild_env(template, {"TOKEN": "abc"})
    assert "# top doc" in text
    assert "TOKEN=abc   # where to get it" in text  # inline comment preserved


def test_rebuild_missing_uses_hint() -> None:
    # blank in template, no old value -> missing with inline hint
    _, rep = rebuild_env("API_TOKEN=   # get from dash\nOTHER=\n", {})
    keys = dict(rep.missing)
    assert keys["API_TOKEN"] == "get from dash"  # noqa: S105 (a template hint)
    assert "OTHER" in keys


def test_rebuild_missing_uses_preceding_comment_when_no_inline() -> None:
    template = "# your tenant id\nTENANT=\n"
    _, rep = rebuild_env(template, {})
    assert dict(rep.missing)["TENANT"] == "your tenant id"


def test_rebuild_placeholder_old_value_not_carried() -> None:
    # An old value that is itself a placeholder must NOT be carried; key stays missing.
    template = "DOMAIN=\n"
    _, rep = rebuild_env(template, {"DOMAIN": "yourdomain.com"})
    assert "DOMAIN" in dict(rep.missing)
    assert rep.carried_over == []


def test_rebuild_reports_orphans() -> None:
    template = "KEEP=\n"
    _, rep = rebuild_env(template, {"KEEP": "v", "GONE": "old", "ALSO_GONE": "x"})
    assert rep.orphans == ["ALSO_GONE", "GONE"]


def test_rebuild_appends_orphans_not_dropped() -> None:
    # Orphan values must survive into the new file (never silently dropped).
    template = "KEEP=\n"
    text, rep = rebuild_env(template, {"KEEP": "v", "DB_PASSWORD": "fake"})
    assert "DB_PASSWORD=fake" in text
    assert "carried over from your previous .env" in text
    assert rep.orphans == ["DB_PASSWORD"]


def test_rebuild_export_prefix_preserved() -> None:
    text, _ = rebuild_env("export TOKEN=\n", {"TOKEN": "v"})
    assert "export TOKEN=v" in text


def test_rebuild_trailing_newline_preserved() -> None:
    text, _ = rebuild_env("A=\n", {"A": "1"})
    assert text.endswith("\n")


# ── renames ──────────────────────────────────────────────────────────────────


def test_apply_renames_noop_when_none() -> None:
    values = {"A": "1"}
    out, applied = apply_renames(values, None)
    assert out == values
    assert applied == []


def test_apply_renames_migrates_value_and_retires_old_key() -> None:
    out, applied = apply_renames({"OLD": "v"}, {"OLD": "NEW"})
    assert out == {"NEW": "v"}
    assert applied == [("OLD", "NEW")]


def test_apply_renames_does_not_overwrite_existing_new_value() -> None:
    out, applied = apply_renames({"OLD": "old-val", "NEW": "new-val"}, {"OLD": "NEW"})
    assert out == {"NEW": "new-val"}  # NEW wins, not overwritten
    assert applied == []  # not migrated since NEW already had a value


def test_rebuild_env_applies_renames_before_carry_over() -> None:
    template = "NEW_KEY=\n"
    text, rep = rebuild_env(template, {"OLD_KEY": "secret"}, renames={"OLD_KEY": "NEW_KEY"})
    assert "NEW_KEY=secret" in text
    assert rep.renamed == [("OLD_KEY", "NEW_KEY")]
    assert rep.orphans == []  # OLD_KEY retired, not reported as an orphan
    assert "OLD_KEY" not in text


# ── diff ─────────────────────────────────────────────────────────────────────


def test_keys_of() -> None:
    assert keys_of("A=1\n# c\nB=2\nexport C=3\n") == {"A", "B", "C"}


def test_diff_keys() -> None:
    rep = diff_keys("A=1\nB=2\n", "B=2\nC=3\n")
    assert rep.only_a == ["A"]
    assert rep.only_b == ["C"]
    assert rep.a_count == 2
    assert rep.b_count == 2


# ── reorg / inline comments ─────────────────────────────────────────────────


def test_split_inline_comment_plain() -> None:
    assert split_inline_comment("value") == ("value", None)


def test_split_inline_comment_splits_two_space_hash() -> None:
    value, comment = split_inline_comment("value  # a note")
    assert value == "value"
    assert comment == "# a note"


def test_split_inline_comment_single_space_is_split_as_in_migrate() -> None:
    assert split_inline_comment("Two Words #x") == ("Two Words", "#x")


def test_split_inline_comment_quoted_value_untouched() -> None:
    assert split_inline_comment('"a # b"') == ('"a # b"', None)


def test_fix_inline_comments_moves_comment_above() -> None:
    lines = ["KEY=value  # a note", "OTHER=x"]
    out, fixed = fix_inline_comments(lines)
    assert fixed == 1
    assert out == ["# a note", "KEY=value", "OTHER=x"]


def test_fix_inline_comments_noop_when_no_inline() -> None:
    lines = ["KEY=value", "# already a comment", "OTHER=x"]
    out, fixed = fix_inline_comments(lines)
    assert fixed == 0
    assert out == lines


def test_parse_blocks_and_render_roundtrip() -> None:
    lines = ["# header", "A=1", "B=2", "", "# next", "C=3"]
    blocks = parse_blocks(lines)
    assert render_blocks(blocks) == lines


def test_reorder_matches_structure_order() -> None:
    structure = ["# sect", "A=", "B="]
    target = ["B=2", "A=1"]
    new_lines, report = reorder(structure, target)
    assert new_lines == ["# sect", "A=1", "B=2"]
    assert report.matched_keys == 2
    assert report.drift_keys == []
    assert report.missing_keys == []


def test_reorder_reports_missing_and_drift() -> None:
    structure = ["A="]
    target = ["A=1", "EXTRA=2"]
    new_lines, report = reorder(structure, target)
    assert report.missing_keys == []
    assert report.drift_keys == ["EXTRA"]
    assert "EXTRA=2" in new_lines


def test_reorder_missing_key_left_out_not_fabricated() -> None:
    structure = ["A=", "B="]
    target = ["A=1"]
    _, report = reorder(structure, target)
    assert report.missing_keys == ["B"]


# ── structure report ────────────────────────────────────────────────────────


def test_value_shape() -> None:
    assert value_shape("") == "blank"
    assert value_shape("changeme") == "placeholder"
    assert value_shape("real-value") == "present"


def test_has_inline_comment() -> None:
    assert has_inline_comment("value  # note") is True
    assert has_inline_comment("value") is False
    assert has_inline_comment('"quoted # value"') is False


def test_analyze_structure_finds_duplicates_and_inline() -> None:
    text = "A=1\nA=2\nB=value  # inline\n"
    report = analyze_structure(text)
    assert report["duplicate_keys"] == {"A": 2}
    assert report["inline_comment_lines"] == [3]
    assert report["total_keys"] == 3


# ── push (key extraction / merge) ───────────────────────────────────────────


def test_extract_keys() -> None:
    text = "A=1\nB=2\nC=3\n"
    found = extract_keys(text, {"A", "C"})
    assert found == {"A": "A=1", "C": "C=3"}


def test_extract_keys_ignores_comments_and_blanks() -> None:
    text = "# A=should-not-match\n\nA=1\n"
    found = extract_keys(text, {"A"})
    assert found == {"A": "A=1"}


# ── deliberate blank / none is kept as set ──────────────────────────────────


@pytest.mark.parametrize("old", ["", "none", "None", "NONE", '""', "'none'"])
def test_rebuild_keeps_deliberate_blank_or_none(old: str) -> None:
    text, rep = rebuild_env("KEY=default\n", {"KEY": old})
    assert text == f"KEY={old}\n"
    assert "default" not in text
    assert rep.kept_as_set == ["KEY"]
    assert rep.carried_over == []
    assert rep.missing == []


def test_rebuild_blank_kept_preserves_inline_comment_and_export() -> None:
    text, rep = rebuild_env("export KEY=default  # hint\n", {"KEY": ""})
    assert text == "export KEY=  # hint\n"
    assert rep.kept_as_set == ["KEY"]


def test_rebuild_absent_key_still_gets_template_value() -> None:
    text, rep = rebuild_env("KEY=default\n", {})
    assert text == "KEY=default\n"
    assert rep.kept_as_set == []


def test_rebuild_placeholder_in_old_still_resets_to_template() -> None:
    text, rep = rebuild_env("KEY=default\n", {"KEY": "changeme"})
    assert text == "KEY=default\n"
    assert rep.kept_as_set == []
    assert rep.carried_over == []


@pytest.mark.parametrize("tmpl", ["", "changeme"])
def test_rebuild_blank_old_with_placeholder_template_stays_missing(tmpl: str) -> None:
    text, rep = rebuild_env(f"# hint\nKEY={tmpl}\n", {"KEY": ""})
    assert text == "# hint\nKEY=\n"
    assert dict(rep.missing) == {"KEY": "hint"}
    assert rep.kept_as_set == []


def test_orphan_keeps_its_export_prefix(tmp_path) -> None:
    (tmp_path / ".env.example").write_text("A=\n")
    (tmp_path / ".env").write_text("A=1\nexport K=v\nexport OLD=w\nPLAIN=p\n")
    argv = ["migrate", "--dir", str(tmp_path), "--renames", "OLD=NEW", "--apply"]
    assert cli.main(argv) == 0
    lines = (tmp_path / ".env").read_text().splitlines()
    assert "export K=v" in lines
    assert "export NEW=w" in lines
    assert "PLAIN=p" in lines


def test_report_counts_key_lines_and_unique_names() -> None:
    rep = analyze_structure("A=1\nA=2\nB=3\n")
    assert (rep["total_keys"], rep["unique_keys"]) == (3, 2)


@pytest.mark.parametrize(
    ("line", "value", "comment"),
    [
        ("K=v # c", "v", "# c"),
        ('K="v" # c', '"v"', "# c"),
        ("export K=v # c", "v", "# c"),
        ("K=  # c", "", "# c"),
    ],
)
def test_one_inline_comment_rule(line: str, value: str, comment: str) -> None:
    assert unquote(parse_env(line)["K"]) == unquote(value)
    fixed, count = fix_inline_comments([line])
    assert count == 1
    assert fixed[0] == comment
    assert parse_env("\n".join(fixed))["K"] == value
    rep = analyze_structure(line)
    assert rep["inline_comment_lines"] == [1]
    assert rep["entries"][0]["shape"] == ("present" if value else "blank")


@pytest.mark.parametrize("line", ['K="a # b"', "K=a#b", "K=#b", 'K="a" b # c"', "K=a  "])
def test_hash_that_is_not_a_comment_is_left_alone(line: str) -> None:
    assert fix_inline_comments([line]) == ([line], 0)
    assert analyze_structure(line)["inline_comment_lines"] == []

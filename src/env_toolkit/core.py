"""Core .env migration engine — parsing, value carry-over, reporting.

Pure stdlib. Human-facing report structures carry key names and template
hint-comments; secret VALUES are left out, except in the cases under "Known
limits" in the README. The caller is responsible for mode-0600 permissions and
atomic writes (see fsutil.py).
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

# KEY=value line. Accepts an optional `export ` prefix. Value + optional inline
# comment are captured together in `rest` and split by split_value().
_ASSIGN = re.compile(
    r"^(?P<export>export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)=(?P<rest>.*)$",
    re.DOTALL,  # a quoted value may span lines
)

# Values that are present but not real — treated as "needs operator input" so a
# template placeholder never masquerades as a configured value.
_PLACEHOLDER_EXACT = {
    "", "changeme", "change-me", "changme", "todo", "tbd", "xxx", "xxxx",
    "your-value-here", "replace-me", "replaceme", "none", "null",
}
_PLACEHOLDER_PATTERNS = (
    re.compile(r"^your[-_].", re.I),          # your-tailnet, your_domain, ...
    re.compile(r"^<.*>$"),                       # <fill-in>
    re.compile(r"\byourdomain\.com\b", re.I),   # user@yourdomain.com, yourdomain.com
    re.compile(r"^example\.(com|org|net)$", re.I),
    re.compile(r"\byour-tenant\b", re.I),
    re.compile(r"\byour-.*\.ts\.net\b", re.I),  # your-tailnet.ts.net
)


# The functions `_remote_merge_script` lists are also sent to the remote host by `push`: keep
# them self-contained (they use only `re`, _ASSIGN and each other).


def split_lines(text: str, keepends: bool = False) -> list[str]:
    """Like str.splitlines, but only CRLF, CR and LF end a line: U+2028, form feed and the
    like are part of a value and must be written back as they were."""
    lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+", text)
    return lines if keepends else [line.rstrip("\r\n") for line in lines]


def line_span(line: str) -> int:
    """Physical lines in one logical line."""
    return len(split_lines(line)) or 1


def closing_quote(s: str) -> int:
    """Index of the quote closing the one that opens `s`, or -1. Backslash escapes in "..."."""
    q = s[0]
    i = 1
    while i < len(s):
        if q == '"' and s[i] == "\\":
            i += 2
            continue
        if s[i] == q:
            return i
        i += 1
    return -1


def quote_ends_value(s: str) -> bool:
    """True when the quote opening `s` closes it: nothing follows but a comment."""
    end = closing_quote(s)
    if end == -1:
        return False
    tail = s[end + 1 :]
    if not tail.strip() or re.match(r"\s+#", tail):
        return True
    return tail.startswith("#") and s[0] not in tail


def logical_lines(text: str, keepends: bool = False) -> list[str]:
    """Like split_lines(), but a quoted value spanning lines stays one element.

    Lines are joined only when the closing quote is followed by nothing or a comment, so a
    stray quote does not swallow the assignments after it.
    """
    lines = split_lines(text, keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        m = _ASSIGN.match(lines[i].strip())
        rest = m.group("rest").lstrip() if m else ""
        if rest[:1] in ("'", '"') and closing_quote(rest) == -1:
            joined = lines[i]
            for j in range(i + 1, len(lines)):
                joined += lines[j]
                value = joined.split("=", 1)[1].strip()
                if closing_quote(value) != -1:
                    if quote_ends_value(value):
                        out.append(joined)
                        i = j
                    else:
                        out.append(lines[i])
                    break
            else:
                out.append(lines[i])
        else:
            out.append(lines[i])
        i += 1
    return out if keepends else [line.rstrip("\r\n") for line in out]


def wrapped_tails(text: str) -> set[int]:
    """Numbers of the lines that are the padded last line of a wrapped base64 value.

    `abcd==` and `abcd=` also parse as KEY=value. One `=` counts only below a full 64 or 76
    column line, and with a lower-case letter, so an ordinary blank `KEY=` never does.
    """
    tails: set[int] = set()
    number = 1
    above = ""  # the value, or the whole bare line, just above
    for line in logical_lines(text):
        s = line.strip()
        if re.fullmatch(r"[A-Za-z0-9+/_-]+", above) and (
            re.fullmatch(r"[A-Za-z_]\w*==+", s)
            or (
                len(above) in (64, 76)
                and re.fullmatch(r"[A-Za-z0-9+/]+", above)
                and re.search(r"[a-z]", above)
                and re.search(r"[A-Z]", above)
                and re.fullmatch(r"[A-Za-z0-9]+=", s)
                and re.search(r"[a-z]", s)
                and len(s) % 4 == 0
            )
        ):
            tails.add(number)
        # The value however it is spelled: `K = x`, `my.key=x`, `K: x`, `# K=x`, `"x`.
        m = re.match(r"(?:#\s*)?(?:export\s+)?[A-Za-z_][\w.-]*\s*[=:](.*)", s, re.DOTALL)
        above = (m.group(1) if m else s).strip().lstrip("\"'")
        number += line_span(line)
    return tails


def unreadable_lines(text: str) -> list[int]:
    """Numbers of the lines that are neither blank, comment nor a complete KEY=value."""
    bad: list[int] = []
    tails = wrapped_tails(text)
    physical = split_lines(text)
    number = 1
    for line in logical_lines(text):
        s = line.strip()
        if s and not s.startswith("#"):
            m = _ASSIGN.match(s)
            rest = m.group("rest").lstrip() if m else ""
            cut_pem = rest.startswith("-----BEGIN ") and "-----END " not in rest
            # Unfilled placeholders: `...` after the header, or a bare header with no body below.
            if cut_pem and re.match(r"-----BEGIN [^-]*-----(?:\.\.\.|\u2026)(?:\s+#|$)", rest):
                cut_pem = False
            elif cut_pem and re.fullmatch(r"-----BEGIN [^-]*-----(?:\s+#.*)?", rest):
                nxt = next((p.strip() for p in physical[number:] if p.strip()), "#")
                after = _ASSIGN.match(nxt)
                # A body line has at most `=` padding after its first `=`.
                # A name with `_` is never PEM body, even when blank.
                other = after and (after.group("rest").strip("=") or "_" in after.group("key"))
                cut_pem = not (nxt.startswith("#") or other)
                # Whatever comes first: an END line below makes it a body after all.
                marker = next(
                    (
                        p.strip()
                        for p in physical[number:]
                        if "-----BEGIN " in p or p.strip().startswith("-----END ")
                    ),
                    "",
                )
                cut_pem = cut_pem or marker.startswith("-----END ")
            if not m or (rest[:1] in ("'", '"') and closing_quote(rest) == -1) or cut_pem:
                bad.append(number)
            elif number in tails:
                bad.append(number)
        number += line_span(line)
    return bad


def cut_off_keys(text: str) -> set[str]:
    """KEYs whose value cannot be read whole: an open quote, or unreadable lines right after."""
    bad = set(unreadable_lines(text))
    # A line that is plainly a declaration of its own is not the rest of the value above it.
    # Only `=` after a name with a dash is base64url padding, not a declaration. A space or
    # a dot before a single `=` cannot be base64 at all.
    # `set +a`, a `[section]` header and `2FA_KEY=1` are lines of their own too.
    own = re.compile(
        r"export\s|[A-Za-z_](?:[\w.-]*\s+|[\w-]*\.[\w.-]*)=(?!=+$)|[A-Za-z_]\w*-[\w.-]*=(?!=*$)"
        r"|set\s+[-+]|\[[A-Za-z_][\w .:-]*\]$|\d+[A-Za-z_]\w*=(?!=*$)"
    )
    physical = split_lines(text)
    out: set[str] = set()
    number = 1
    for line in logical_lines(text):
        after = number + line_span(line)
        s = line.strip()
        m = _ASSIGN.match(s) if not s.startswith("#") else None
        nxt = physical[after - 1].strip() if after <= len(physical) else ""
        # `abcd==` parses as KEY=value, but it is the padded tail of a wrapped value.
        wrapped = re.fullmatch(r"[A-Za-z_]\w*==+", nxt) or (after in bad and not own.match(nxt))
        continued = (
            bool(wrapped)
            and m is not None
            and not (
                m.group("rest").lstrip()[:1] in ("'", '"')
                and quote_ends_value(m.group("rest").lstrip())
            )
        )
        if m and (number in bad or continued):
            out.add(m.group("key"))
        number = after
    return out


def split_value(rest: str) -> tuple[str, str]:
    """Split a raw RHS into (value, inline_comment_suffix).

    The value ends at the first ` #` (space-hash) that is NOT inside quotes;
    everything from that space onward (including the leading space) is the
    comment suffix, preserved verbatim so a rebuilt line keeps its template
    documentation. A leading-quote value has its comment split after the
    closing quote.
    """
    s = rest
    lead = len(s) - len(s.lstrip())
    if s[lead : lead + 1] in ("'", '"'):
        end = closing_quote(s[lead:])
        # Text glued on after the quote is part of the value, `#` and all: keep the lot.
        if end != -1 and not quote_ends_value(s[lead:]):
            return s, ""
        if end != -1:
            end += lead
            value = s[: end + 1]
            comment = s[end + 1 :]
            return value, comment
        if end == -1:
            return s, ""  # unbalanced quote: treat whole thing as value
    # Unquoted: an inline comment is a ` #` sequence.
    m = re.search(r"\s+#", s)
    if m:
        return s[: m.start()], s[m.start() :]
    return s, ""


def open_delimiter(value: str) -> bool:
    """True for a value that opens a triple quote or backtick and does not end with it."""
    for mark in ('"""', "'''", "`"):
        if value.startswith(mark):
            return len(value) < 2 * len(mark) or not value.endswith(mark)
    return False


def shell_tokens(text: str) -> list[str]:
    """`text` cut as a shell reads it: whole quoted strings, escapes, a comment, single characters.

    A token that is only a quote mark (or `$'`, `$"`) opens a string that is never closed.
    """
    return re.findall(
        r"""\$'(?:\\.|[^'\\])*'|'[^']*'|\$?"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`|\\.|\s#.*|\$["']|.""",
        text,
        re.DOTALL,
    )


def continues(line: str) -> bool:
    """True for a line whose last backslash joins the next line to it."""
    return not line.lstrip().startswith("#") and shell_tokens(line)[-1:] == ["\\"]


def leaves_open(raw: str, below: list[str]) -> bool:
    """True when the text after `=` may go on on a later line: it ends in a backslash, leaves a
    bracket or `$(` open, or opens a quote that a line in `below` could close.

    Brackets count only where the value starts with one or after `$`, so `a{b` is a value.
    """
    start = raw.lstrip(" \t")
    if start[:1] in ("'", '"') and quote_ends_value(start):
        return False
    # Trailing space and an inline comment are dropped when the value is sent or written back,
    # so a backslash before either of them becomes the last character.
    tokens = shell_tokens(raw.rstrip())
    value = split_value(raw)[0].rstrip()
    if tokens[-1:] == ["\\"] or shell_tokens(value)[-1:] == ["\\"]:
        return True
    after_dollar = {tokens[i + 1] for i, t in enumerate(tokens[:-1]) if t == "$"}
    for opening, closing in ("()", "{}", "[]"):
        opens = start.startswith(opening) or (opening != "[" and opening in after_dollar)
        if opens and tokens.count(opening) > tokens.count(closing):
            return True
    unclosed = ("'", '"', "`", "$'", '$"')
    quotes = {t[-1] for t in tokens if t in unclosed}
    # `$'...` and `$"...` are never a plain value.
    if start[:2] in ("$'", '$"') and start[:2] in tokens:
        return True
    for line in below if quotes else []:
        s = line.strip()
        for t in shell_tokens(s):
            # In a comment, only a quote that ends the line: `# don't` closes nothing.
            if t in unclosed and t[-1] in quotes and (not s.startswith("#") or s.endswith(t[-1])):
                return True
    return False


def clear_declaration(s: str, strict_blank: bool = False) -> bool:
    """True when the stripped line `s` is a line of its own, not a piece of the value above.

    `strict_blank`: a blank `NAME=` counts only for an upper-case name that holds `_`.
    """
    # Shell and ini lines that a wrapped base64 value cannot look like.
    if re.match(
        r"(?:export\s+[A-Za-z_]\w*|set\s+[-+][A-Za-z]+(?:\s+[-+]?[A-Za-z]+)*"
        r"|\[[A-Za-z_][\w .:-]*\])$"
        r"|[A-Za-z_](?:[\w.-]*\s+|[\w-]*\.[\w.-]*)=(?!=+$)"
        r"|\d+[A-Za-z_]\w*=(?!=*$)",
        s,
    ):
        return True
    m = re.match(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)=(.*)", s, re.DOTALL)
    if not m:
        return False
    key, value = m.group(1), split_value(m.group(2))[0].strip()
    if strict_blank and not value.strip("="):
        return key.isupper() and "_" in key
    return key.isupper() or (value[:1] not in ("", "=") and (key.islower() or "_" in key))


def unsendable_keys(text: str, keys: set[str]) -> set[str]:
    """KEYs among `keys` whose line may not be the whole value: `push` must not send or replace it.

    A properly quoted value is whole. An unquoted one must leave nothing open and needs nothing
    but blank lines and plain comments down to the next clear declaration, which is not indented
    further than it is. A line that continues the one above is no value of its own.
    """
    lines = logical_lines(text)
    out: set[str] = set()
    for i, line in enumerate(lines):
        m = _ASSIGN.match(line.strip())
        if not m or m.group("key") not in keys:
            continue
        # Not the stripped line: strip() would hide the very characters that get cut.
        raw = line.split("=", 1)[1]
        if (i and continues(lines[i - 1])) or leaves_open(raw, lines[i + 1 :]):
            out.add(m.group("key"))
            continue
        indent = len(line) - len(line.lstrip())
        start = raw.lstrip(" \t")
        if start[:1] in ("'", '"') and quote_ends_value(start):
            continue
        value, comment = split_value(raw)
        value = value.strip(" \t")
        gap = comment[: len(comment) - len(comment.lstrip())]
        header = re.search(r"-----BEGIN |---- BEGIN ", value)
        if (
            value != value.strip()
            or gap.strip(" \t")
            or open_delimiter(value)
            or (header and not re.search(r"-----END |---- END ", value[header.end() :]))
        ):
            out.add(m.group("key"))
            continue
        for below in lines[i + 1 :]:
            s = below.strip()
            if not s:
                continue
            if s.startswith("#"):
                if re.match(r"#(?:$|[\s#=-]|(?:export\s+)?[A-Z_][A-Z0-9_]*=)", s):
                    continue
            elif clear_declaration(s, strict_blank=True):
                if len(below) - len(below.lstrip()) <= indent:
                    break
            out.add(m.group("key"))
            break
    return out


def unclear_lines(
    text: str, declared: set[str] | None = None, known: set[str] | None = None
) -> list[int]:
    """Numbers of the lines that may be a piece of the value above them, or that leave a value
    open with nothing right below.

    `declared`: keys the template or structure has. `known`: its stripped lines, for the lines
    that are no KEY=value at all.
    """
    bad: set[int] = set()
    lines = logical_lines(text)
    number = 1
    pending = False  # the line above goes on
    margin: int | None = None  # indent of the unquoted KEY=value line above
    for i, line in enumerate(lines):
        s = line.strip()
        if s and pending:
            bad.add(number)
            pending = False
        if s and not s.startswith("#"):
            indent = len(line) - len(line.lstrip())
            if margin is not None and indent > margin:
                bad.add(number)
            margin = None
            goes_on = continues(line)
            m = _ASSIGN.match(s)
            if m:
                value = split_value(m.group("rest"))[0].strip()
                vouched = m.group("key") in (declared or ()) or clear_declaration(s)
                if open_delimiter(value) or not vouched:
                    bad.add(number)
                raw = line.split("=", 1)[1]
                goes_on = leaves_open(raw, lines[i + 1 :])
                start = raw.lstrip(" \t")
                if not (start[:1] in ("'", '"') and quote_ends_value(start)):
                    margin = indent
            elif s not in (known or ()):
                # An open quote under a name not read as a key still runs on into the next line.
                start = s.partition("=")[2].lstrip()
                opened = start[:1] in ("'", '"') and closing_quote(start) == -1
                if opened or not clear_declaration(s):
                    bad.add(number)
            if goes_on:
                if i + 1 < len(lines) and lines[i + 1].strip():
                    pending = True
                else:
                    bad.add(number)
        number += line_span(line)
    return sorted(bad)


def unquote(value: str) -> str:
    """Strip a single matched surrounding quote pair (for placeholder tests)."""
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        return v[1:-1]
    return v


def is_placeholder(value: str) -> bool:
    """True when a value is empty or a recognizable template placeholder."""
    v = unquote(value).strip()
    if v.lower() in _PLACEHOLDER_EXACT:
        return True
    return any(p.search(v) for p in _PLACEHOLDER_PATTERNS)


def is_deliberate_blank(value: str) -> bool:
    """True for a value the user deliberately set to blank or `none` (any case).

    Only these two are deliberate choices; other placeholders (`changeme`,
    `null`, `your-...`) still mean "needs input".
    """
    v = unquote(value).strip().lower()
    return v == "" or v == "none"


def parse_env(text: str) -> dict[str, str]:
    """Parse env text into {KEY: raw_value} (value token, inline comment removed).

    Last assignment wins (mirrors dotenv/compose). Comment and blank lines are
    ignored. The value is returned as written (quotes preserved); use unquote()
    for comparisons.
    """
    out: dict[str, str] = {}
    for line in logical_lines(text):
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _ASSIGN.match(line.strip())
        if not m:
            continue
        value, _ = split_value(m.group("rest"))
        out[m.group("key")] = value.strip()
    return out


def exported_keys(text: str) -> set[str]:
    """KEY names whose last assignment is written `export KEY=`."""
    last: dict[str, bool] = {}
    for line in logical_lines(text):
        m = _ASSIGN.match(line.strip())
        if m:
            last[m.group("key")] = bool(m.group("export"))
    return {key for key, export in last.items() if export}


@dataclass
class MigrationReport:
    """Outcome of a migration: KEY names + hints, no values, except as in the
    README's "Known limits"."""

    carried_over: list[str] = field(default_factory=list)
    kept_as_set: list[str] = field(default_factory=list)  # deliberate blank/none
    missing: list[tuple[str, str]] = field(default_factory=list)  # (key, hint)
    orphans: list[str] = field(default_factory=list)
    template_keys: int = 0
    renamed: list[tuple[str, str]] = field(default_factory=list)  # (old_name, new_name)
    dropped: list[str] = field(default_factory=list)  # old names whose value is not carried


def _template_hint(comment_suffix: str, prev_comments: list[str]) -> str:
    """Best available human hint for a missing key: inline comment, else the
    nearest preceding full-line comment, else empty."""
    inline = comment_suffix.strip().lstrip("#").strip()
    if inline:
        return inline
    for c in reversed(prev_comments):
        c = c.strip().lstrip("#").strip()
        if c:
            return c
    return ""


def apply_renames(
    old_values: dict[str, str], renames: dict[str, str] | None
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Migrate values from old key names to new key names before carry-over.

    `renames` maps {old_name: new_name}. For each pair where the old key is
    present in `old_values`: if the new key is absent (or blank) in
    `old_values`, the old key's value is migrated onto the new key name; the
    old key is always removed from the returned mapping (it is a retired
    name, never carried forward as an orphan). Returns (new_values, applied)
    where `applied` is a list of (old_name, new_name) pairs actually migrated
    (value copied) — the names are the ones given in `renames`.

    A no-op (returns old_values unchanged, empty applied list) when
    `renames` is None or empty — the default, generic behavior.
    """
    if not renames:
        return old_values, []
    values = dict(old_values)
    applied: list[tuple[str, str]] = []
    for old_name, new_name in renames.items():
        if old_name not in values:
            continue
        old_val = values.pop(old_name)
        new_val = values.get(new_name, "")
        if new_name not in values or (is_placeholder(new_val) and not is_placeholder(old_val)):
            values[new_name] = old_val
            applied.append((old_name, new_name))
    return values, applied


def _values_along(old: str, renames: dict[str, str], values: dict[str, str]) -> list[str | None]:
    """The values under the keys `old` is renamed to, step by step; other pairs do not count."""
    seen: set[str] = set()
    out: list[str | None] = []
    key = old
    while key in renames and key not in seen:
        seen.add(key)
        key = renames[key]
        out.append(values.get(key))
    return out


def rebuild_env(
    template_text: str,
    old_values: dict[str, str],
    renames: dict[str, str] | None = None,
    eol: str = "\n",
    exported: set[str] | None = None,
) -> tuple[str, MigrationReport]:
    """Rebuild an .env from the template, substituting old values where present.

    - Template comment/blank lines are preserved (keeps documentation).
    - `eol` ends every line written; line ends inside a carried value stay as they were.
    - `exported`: old keys written as `export KEY=`; an orphan among them keeps the prefix.
    - `renames` (optional, default none): {old_name: new_name} mapping applied
      to `old_values` BEFORE carry-over, via apply_renames() — an old key's
      value migrates onto the new key name and the old key is retired (never
      surfaces as an orphan). Caller-supplied only; env-toolkit ships no
      built-in renames.
    - For each `KEY=` line: if old_values has a non-placeholder value for KEY,
      the template's value token is replaced with it (export prefix + inline
      comment preserved); otherwise the template line is kept unchanged.
    - A key present in old_values with a blank or `none` (any case) value is a
      deliberate choice: carried over as-is (never replaced by the template
      default) and listed in `kept_as_set` when the template has a real default;
      if the template value is itself blank/placeholder it stays in `missing`. A key absent from
      old_values gets the template value; a template placeholder in old_values
      (e.g. `changeme`) is not carried.
    - `missing`  = template keys whose FINAL value is still empty/placeholder.
    - `orphans`  = keys present in old_values but absent from the template. These
      are NOT dropped — a live value the template forgot (e.g. a secret a
      generator adds at runtime) must never be lost. They are appended to the
      new file under a clearly-marked section AND reported, so the operator can
      keep them or prune genuinely-deprecated ones.
    """
    template_text = re.sub(r"\r\n|\r|\n", eol, template_text)
    before = old_values
    old_values, renamed = apply_renames(old_values, renames)
    report = MigrationReport()
    report.renamed = renamed
    exported = set(exported or ())
    for old_name, new_name in renamed:
        exported.discard(new_name)
        if old_name in exported:
            exported.add(new_name)
    report.dropped = [
        old
        for old in renames or {}
        if old in before
        and not is_placeholder(before[old])
        and before[old] not in _values_along(old, renames or {}, old_values)
    ]
    out_lines: list[str] = []
    recent_comments: list[str] = []
    seen_template_keys: set[str] = set()

    for line in logical_lines(template_text):
        stripped = line.strip()
        m = _ASSIGN.match(stripped)
        if not m:
            out_lines.append(line)
            if stripped.startswith("#"):
                recent_comments.append(stripped)
            elif not stripped:
                recent_comments.clear()
            continue

        key = m.group("key")
        seen_template_keys.add(key)
        tmpl_value, comment = split_value(m.group("rest"))
        export = m.group("export") or ""
        old = old_values.get(key)
        # `"x"#c` is a comment, `x#c` is not: keep it one behind an unquoted old value.
        spaced = comment
        if old is not None and comment.startswith("#") and not old.startswith(("'", '"')):
            spaced = f" {comment}"

        if old is not None and is_deliberate_blank(old):
            # Deliberately blank/none in the live .env: carry as-is, never
            # substitute the template default.
            out_lines.append(f"{export}{key}={old}{spaced}")
            if is_placeholder(tmpl_value):
                # Template has no real default: the user must still see this
                # needs input (callers rely on the missing list).
                report.missing.append((key, _template_hint(comment, recent_comments)))
            else:
                report.kept_as_set.append(key)
        elif old is not None and not is_placeholder(old):
            # Text glued after a quote keeps its comment inside the value: do not add it again.
            if comment.strip() and old.endswith(comment.rstrip()):
                spaced = ""
            out_lines.append(f"{export}{key}={old}{spaced}")
            report.carried_over.append(key)
        else:
            out_lines.append(line)
            if is_placeholder(tmpl_value):
                report.missing.append((key, _template_hint(comment, recent_comments)))
        recent_comments.clear()

    report.template_keys = len(seen_template_keys)
    report.orphans = sorted(k for k in old_values if k not in seen_template_keys)

    # Append orphans (values present in the old .env but absent from the template)
    # so NO live value is ever lost — a stateful secret a generator adds at
    # runtime (e.g. a DB password) would otherwise be dropped and regenerated,
    # breaking existing data. Marked so the operator can prune deprecated ones.
    if report.orphans:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append(
            "# --- env-toolkit: carried over from your previous .env "
            "(not in the current template) ---"
        )
        out_lines.append(
            "# Review these: keep runtime/generated secrets; delete any that are "
            "genuinely deprecated."
        )
        for key in report.orphans:
            prefix = "export " if key in exported else ""
            out_lines.append(f"{prefix}{key}={old_values[key]}")

    text = eol.join(out_lines)
    if template_text.endswith(eol) and not text.endswith(eol):
        text += eol
    return text, report


_BASE64_LINE = re.compile(r"[A-Za-z0-9+/]+={0,2}")


def pem_body_lines(text: str) -> set[int]:
    """Numbers of the lines inside a PEM block that no quote holds together.

    Such a line can parse as `KEY=`, so its "name" is a piece of the secret. With no END line,
    only the base64-looking lines that follow are taken.
    """
    physical = [line.strip() for line in split_lines(text)]
    body: set[int] = set()
    number = 1
    for line in logical_lines(text):
        first = number + line_span(line)
        number = first
        s = line.strip()
        # Anywhere in the line: `K = -----BEGIN`, `K: -----BEGIN`, `# K=`, `-----END C-----...`.
        at = s.rfind("-----BEGIN ")
        value = s[at:]
        if at == -1 or "-----END " in value:
            continue
        end = next(
            (
                n
                for n in range(first, len(physical) + 1)
                if "-----BEGIN " in physical[n - 1] or "-----END " in physical[n - 1]
            ),
            None,
        )
        last = "" if end is None else physical[end - 1]
        closes = "-----END " in last and (
            "-----BEGIN " not in last or last.find("-----END ") < last.find("-----BEGIN ")
        )
        # A comment that only mentions an END marker closes nothing.
        if end is not None and closes and not last.startswith("#"):
            body.update(range(first, end + 1))
            continue
        # A comment that only mentions a header hides nothing.
        # A note after the header is allowed only when an END was found, though commented out:
        # without one it is a placeholder, and the line below may be a blank key.
        header = r"-----BEGIN [^-]*-----" + (r"(?:\s+#.*)?" if closes else "")
        if s.startswith("#") or not re.fullmatch(header, value.rstrip()):
            continue  # e.g. an unfilled `-----BEGIN KEY-----...` placeholder
        n = first
        while n <= len(physical) and _BASE64_LINE.fullmatch(physical[n - 1]):
            body.add(n)
            n += 1
    return body


# ── diff ─────────────────────────────────────────────────────────────────────


def keys_of(text: str) -> set[str]:
    """Return the set of KEY names assigned in `text` (values never read)."""
    out: set[str] = set()
    hidden = pem_body_lines(text) | wrapped_tails(text)
    number = 1
    for line in logical_lines(text):
        s = line.strip()
        m = _ASSIGN.match(s) if not s.startswith("#") else None
        if m and number not in hidden:
            out.add(m.group("key"))
        number += line_span(line)
    return out


@dataclass
class DiffReport:
    """Key-name diff between two env-shaped texts. Values are not compared; a
    name can be part of a secret in the README's "Known limits" cases."""

    only_a: list[str] = field(default_factory=list)
    only_b: list[str] = field(default_factory=list)
    a_count: int = 0
    b_count: int = 0


def diff_keys(text_a: str, text_b: str) -> DiffReport:
    a, b = keys_of(text_a), keys_of(text_b)
    return DiffReport(
        only_a=sorted(a - b),
        only_b=sorted(b - a),
        a_count=len(a),
        b_count=len(b),
    )


# ── reorg ────────────────────────────────────────────────────────────────────

def split_inline_comment(raw_value: str) -> tuple[str, str | None]:
    """Return (value_without_comment, comment_text_or_None), by split_value()'s rule."""
    value, comment = split_value(raw_value)
    if not comment.strip().startswith("#"):
        return raw_value, None
    return value, comment.strip()


def fix_inline_comments(lines: list[str]) -> tuple[list[str], int]:
    """Move inline trailing comments onto their own line above the KEY= line.

    Returns (new_lines, count_fixed).
    """
    out: list[str] = []
    fixed = 0
    for line in lines:
        stripped = line.strip()
        m = _ASSIGN.match(stripped) if stripped and not stripped.startswith("#") else None
        if not m:
            out.append(line)
            continue
        key = m.group("key")
        export = m.group("export") or ""
        value, comment = split_inline_comment(m.group("rest"))
        if comment is None:
            out.append(line)
            continue
        out.append(comment)
        out.append(f"{export}{key}={value}")
        fixed += 1
    return out, fixed


@dataclass
class EnvBlock:
    """A comment header (0+ lines) followed by a run of key lines (0+)."""

    comment_lines: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)  # key names, in order
    key_lines: dict[str, str] = field(default_factory=dict)  # key -> raw 'KEY=value' line


def parse_blocks(lines: list[str]) -> list[EnvBlock]:
    """Parse into EnvBlocks: each contiguous (comments)+(keys) run is one block.

    A blank line ends the current block and is preserved as its own separator
    block.
    """
    blocks: list[EnvBlock] = []
    current = EnvBlock()

    def flush() -> None:
        nonlocal current
        if current.comment_lines or current.keys:
            blocks.append(current)
        current = EnvBlock()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush()
            blocks.append(EnvBlock(comment_lines=[""]))
            continue
        if stripped.startswith("#"):
            if current.keys:
                flush()
            current.comment_lines.append(line)
            continue
        m = _ASSIGN.match(stripped)
        if m:
            current.keys.append(m.group("key"))
            current.key_lines[m.group("key")] = line
        else:
            if current.keys:
                flush()
            current.comment_lines.append(line)
    flush()
    return blocks


def render_blocks(blocks: list[EnvBlock]) -> list[str]:
    out: list[str] = []
    for b in blocks:
        out.extend(b.comment_lines)
        for k in b.keys:
            out.append(b.key_lines[k])
    return out


def moved_odd_lines(before: list[str], after: list[str]) -> list[int]:
    """Numbers, in `before`, of the odd lines (not blank, comment or KEY=value) that `after`
    does not keep between the same two lines and with the same keys above.

    The keys above matter for `set -a` ... `set +a`: a key that crosses one changes its export.
    """

    def places(lines: list[str]) -> list[tuple[int, tuple[str, str, str, frozenset[str]]]]:
        bare: list[str | None] = [None]  # None: start or end of the file
        keys: list[str | None] = [None]
        numbers = [0]
        number = 1
        for line in lines:
            s = line.strip()
            m = _ASSIGN.match(s)
            if m:
                value = split_inline_comment(m.group("rest"))[0].rstrip()
                s = f"{m.group('export') or ''}{m.group('key')}={value}"
            bare.append(s)
            keys.append(m.group("key") if m else None)
            numbers.append(number)
            number += line_span(line)
        bare.append(None)
        out = []
        above: set[str] = set()
        for i in range(1, len(bare) - 1):
            s = bare[i]
            key = keys[i]
            if key:
                above.add(key)
            elif s and not s.startswith("#"):
                place = (repr(bare[i - 1]), s, repr(bare[i + 1]), frozenset(above))
                out.append((numbers[i], place))
        return out

    kept = Counter(place for _, place in places(after))
    moved: list[int] = []
    for number, place in places(before):
        if kept[place]:
            kept[place] -= 1
        else:
            moved.append(number)
    return moved


@dataclass
class ReorgReport:
    matched_keys: int = 0
    drift_keys: list[str] = field(default_factory=list)
    missing_keys: list[str] = field(default_factory=list)


def reorder(structure_lines: list[str], target_lines: list[str]) -> tuple[list[str], ReorgReport]:
    """Reorder target_lines to follow structure_lines' block grouping/order.

    - `matched_keys`  = keys present in both, reordered to structure's position.
    - `missing_keys`  = keys in structure, absent from target — left out, never
      fabricated.
    - `drift_keys`    = keys in target, absent from structure — appended to a
      trailing "drift" block rather than silently dropped.
    """
    structure_blocks = parse_blocks(structure_lines)
    target_blocks = parse_blocks(target_lines)

    target_key_lines: dict[str, str] = {}
    for b in target_blocks:
        target_key_lines.update(b.key_lines)

    structure_keys: set[str] = set()
    for b in structure_blocks:
        structure_keys.update(b.keys)

    out_blocks: list[EnvBlock] = []
    matched: list[str] = []
    missing: list[str] = []
    for b in structure_blocks:
        new_block = EnvBlock(comment_lines=list(b.comment_lines))
        for k in b.keys:
            if k in target_key_lines:
                new_block.keys.append(k)
                new_block.key_lines[k] = target_key_lines[k]
                matched.append(k)
            else:
                missing.append(k)
        out_blocks.append(new_block)

    drift = sorted(set(target_key_lines) - structure_keys)
    if drift:
        drift_block = EnvBlock(
            comment_lines=[
                "",
                "# --- env-toolkit: drift — present in target, absent from structure ---",
                "# These keys have no template entry. Each should get a proper section",
                "# above (with a one-line purpose comment) in a follow-up — this block",
                "# only prevents them from being silently dropped by this reorg.",
            ]
        )
        for k in drift:
            drift_block.keys.append(k)
            drift_block.key_lines[k] = target_key_lines[k]
        out_blocks.append(drift_block)

    report = ReorgReport(matched_keys=len(matched), drift_keys=drift, missing_keys=sorted(missing))
    return render_blocks(out_blocks), report


# ── structure report ────────────────────────────────────────────────────────

_PLACEHOLDER_MARKERS = (
    "changeme", "change_me", "your-", "your_", "replace", "placeholder",
    "example.com", "xxxx", "<", "todo",
)


def value_shape(raw_value: str) -> str:
    """Redacted shape of a value: 'blank' | 'placeholder' | 'present'. Never
    the value itself."""
    v = raw_value.strip()
    if not v:
        return "blank"
    low = v.lower()
    if any(m in low for m in _PLACEHOLDER_MARKERS):
        return "placeholder"
    return "present"


def has_inline_comment(raw_value: str) -> bool:
    """True when the value is followed by an inline comment (split_value()'s rule)."""
    return split_inline_comment(raw_value)[1] is not None


def analyze_structure(text: str) -> dict:
    """Redacted structural report of an env-shaped text: line kinds, KEY
    names, value shapes (blank/placeholder/present, not the value),
    duplicate keys, and inline-comment violations. A name can be part of a
    secret in the README's "Known limits" cases."""
    lines = logical_lines(text)
    entries: list[dict] = []
    key_counts: Counter[str] = Counter()
    inline_comment_lines: list[int] = []
    comment_block_starts: list[int] = []

    hidden = pem_body_lines(text) | wrapped_tails(text)
    prev_kind = None
    next_number = 1
    for line in lines:
        i, next_number = next_number, next_number + line_span(line)
        stripped = line.strip()
        if not stripped:
            kind = "blank"
        elif stripped.startswith("#"):
            kind = "comment"
            if prev_kind != "comment":
                comment_block_starts.append(i)
        else:
            m = _ASSIGN.match(stripped) if i not in hidden else None
            if m:
                kind = "key"
                key = m.group("key")
                raw_value = m.group("rest")
                key_counts[key] += 1
                if has_inline_comment(raw_value):
                    inline_comment_lines.append(i)
                entries.append(
                    {
                        "line": i,
                        "kind": kind,
                        "key": key,
                        "shape": value_shape(split_value(raw_value)[0]),
                    }
                )
            else:
                kind = "other"
                entries.append({"line": i, "kind": kind})
        prev_kind = kind

    duplicates = {k: c for k, c in key_counts.items() if c > 1}

    return {
        "total_lines": len(split_lines(text)),
        "total_keys": sum(key_counts.values()),
        "unique_keys": len(key_counts),
        "duplicate_keys": duplicates,
        "duplicate_key_lines": {
            k: [e["line"] for e in entries if e.get("key") == k] for k in duplicates
        },
        "inline_comment_lines": inline_comment_lines,
        "comment_block_count": len(comment_block_starts),
        "entries": entries,
    }


# ── push (key extraction only — no network/SSH; caller wires transport) ─────


def extract_keys(text: str, keys: set[str]) -> dict[str, str]:
    """Return {key: raw 'KEY=value' line} for each requested key found in
    `text`. Values are never read/returned separately — only the raw source
    line, opaque to this function."""
    found: dict[str, str] = {}
    for line in logical_lines(text):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = _ASSIGN.match(s)
        if m and m.group("key") in keys:
            found[m.group("key")] = s
    return found

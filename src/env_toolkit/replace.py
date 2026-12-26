"""Pure logic for `env-toolkit replace` (no I/O; errors carry key names / line
numbers, not values, except in the cases under "Known limits" in the README,
where a line of a secret is read as a key name).

Model: the file is parsed into lines, each remembering its exact EOL. A KEY=value
line is split into (prefix, quote, value, quote, tail) so a replacement can only
ever touch `value` (and, with include_comments, the comment inside `tail`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

BOM = b"\xef\xbb\xbf"
_KEY_RE = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_.]*)=(.*)$", re.DOTALL)
_INLINE_RE = re.compile(r"\s+#")


class Refusal(Exception):
    """Operator-facing refusal. No values, except as in the README's "Known limits"."""


@dataclass
class Line:
    no: int
    kind: str  # "blank" | "comment" | "key"
    text: str  # whole line without EOL (comment/blank)
    eol: str
    key: str = ""
    prefix: str = ""  # through '='
    quote: str = ""
    value: str = ""
    tail: str = ""


@dataclass
class Parsed:
    bom: bool
    lines: list[Line] = field(default_factory=list)


def _parse_rest(rest: str, no: int) -> tuple[str, str, str]:
    """Return (quote, value, tail) for the text after '='."""
    if rest[:1] in ("'", '"'):
        q = rest[0]
        i = 1
        while i < len(rest):
            c = rest[i]
            if q == '"' and c == "\\":
                i += 2
                continue
            if c == q:
                return q, rest[1:i], rest[i + 1 :]
            i += 1
        raise Refusal(f"line {no}: unterminated quoted value (ambiguous)")
    m = _INLINE_RE.search(rest)
    if m:
        return "", rest[: m.start()], rest[m.start() :]
    return "", rest, ""


def parse(raw: bytes) -> Parsed:
    bom = raw.startswith(BOM)
    if bom:
        raw = raw[len(BOM) :]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refusal("file is not valid UTF-8") from None
    pieces = text.split("\n")
    out = Parsed(bom=bom)
    for idx, piece in enumerate(pieces):
        last = idx == len(pieces) - 1
        if last and piece == "":
            break
        no = idx + 1
        eol = ""
        if not last:
            eol = "\n"
            if piece.endswith("\r"):
                piece, eol = piece[:-1], "\r\n"
        if "\r" in piece:
            raise Refusal(f"line {no}: bare CR (ambiguous line ending)")
        s = piece.strip()
        if s == "":
            out.lines.append(Line(no, "blank", piece, eol))
        elif s.startswith("#"):
            out.lines.append(Line(no, "comment", piece, eol))
        else:
            m = _KEY_RE.match(piece)
            if not m:
                raise Refusal(f"line {no}: not KEY=value (odd separator/spacing; ambiguous)")
            q, value, tail = _parse_rest(m.group(3), no)
            key = m.group(2)
            prefix = m.group(1) + key + "="
            out.lines.append(Line(no, "key", piece, eol, key, prefix, q, value, tail))
    return out


def duplicate_keys(p: Parsed) -> list[str]:
    seen: set[str] = set()
    dup: set[str] = set()
    for ln in p.lines:
        if ln.kind == "key":
            (dup if ln.key in seen else seen).add(ln.key)
    return sorted(dup)


def key_names(p: Parsed) -> list[str]:
    return [ln.key for ln in p.lines if ln.kind == "key"]


_LEFT_OK = "(?<![A-Za-z0-9_-])"
_RIGHT_OK = "(?![A-Za-z0-9-])"
_DOT_LABEL = re.compile(r"\.[A-Za-z0-9]")


def make_sub(old: str, word_boundary: bool):
    """Return sub(text, new) -> (text, changed, ambiguous).

    Default (word_boundary): OLD matches only when NOT preceded by [A-Za-z0-9_-]
    and NOT followed by [A-Za-z0-9-]. A match followed by '.'+[A-Za-z0-9]
    (`OLD.<label>`, e.g. old.example.evil.test) is AMBIGUOUS: left unchanged and
    counted. A trailing '.' not followed by a label (FQDN dot) is allowed.
    Case-sensitive. word_boundary=False: plain substring, never ambiguous.
    """
    pat = re.compile((_LEFT_OK if word_boundary else "") + re.escape(old))

    def sub(text: str, new: str) -> tuple[str, int, int]:
        out: list[str] = []
        pos = 0
        changed = amb = 0
        for m in pat.finditer(text):
            e = m.end()
            if word_boundary:
                if text[e : e + 1] and re.match(r"[A-Za-z0-9-]", text[e]):
                    continue
                if _DOT_LABEL.match(text, e):
                    amb += 1
                    continue
            out.append(text[pos : m.start()])
            out.append(new)
            pos = e
            changed += 1
        out.append(text[pos:])
        return "".join(out), changed, amb

    return sub


def render(p: Parsed, lines: list[Line]) -> bytes:
    parts: list[str] = []
    for ln in lines:
        if ln.kind == "key":
            parts.append(ln.prefix + ln.quote + ln.value + ln.quote + ln.tail + ln.eol)
        else:
            parts.append(ln.text + ln.eol)
    data = "".join(parts).encode("utf-8")
    return (BOM + data) if p.bom else data


@dataclass
class Result:
    new_bytes: bytes
    per_key: dict[str, int]
    ambiguous_per_key: dict[str, int]
    comment_count: int
    comment_ambiguous: int
    skipped_unselected: list[str]
    skipped_nomatch: list[str]

    @property
    def total(self) -> int:
        return sum(self.per_key.values()) + self.comment_count

    @property
    def ambiguous_total(self) -> int:
        return sum(self.ambiguous_per_key.values()) + self.comment_ambiguous


def transform(
    p: Parsed,
    old: str,
    new: str,
    keys: set[str] | None,
    include_comments: bool,
    word_boundary: bool,
) -> Result:
    sub = make_sub(old, word_boundary)
    per_key: dict[str, int] = {}
    amb_key: dict[str, int] = {}
    comments = camb = 0
    unselected: list[str] = []
    nomatch: list[str] = []
    out: list[Line] = []
    for ln in p.lines:
        if ln.kind == "comment":
            if include_comments:
                t, n, a = sub(ln.text, new)
                comments += n
                camb += a
                ln = Line(ln.no, ln.kind, t, ln.eol)
            out.append(ln)
            continue
        if ln.kind != "key":
            out.append(ln)
            continue
        if keys is not None and ln.key not in keys:
            unselected.append(ln.key)
            out.append(ln)
            continue
        v, n, a = sub(ln.value, new)
        tail = ln.tail
        if include_comments and tail:
            tail, tn, ta = sub(tail, new)
            comments += tn
            camb += ta
        if n:
            per_key[ln.key] = n
        else:
            nomatch.append(ln.key)
        if a:
            amb_key[ln.key] = a
        out.append(Line(ln.no, "key", ln.text, ln.eol, ln.key, ln.prefix, ln.quote, v, tail))
    return Result(render(p, out), per_key, amb_key, comments, camb, unselected, nomatch)

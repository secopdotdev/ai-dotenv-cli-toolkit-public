"""Independent verifier for `replace`.

Deliberately shares NO code with replace.py (no parse(), no make_sub()): a
separate, simple, line-oriented reference implementation computes what each
output line MUST be from the matching original line, then compares. Messages
carry line numbers / key names, not values, except in the cases under "Known
limits" in the README, where a line of a secret is read as a key name.
"""
from __future__ import annotations

_BOM = b"\xef\xbb\xbf"


def _alnum(c: str) -> bool:
    return c.isascii() and c.isalnum()


def ref_sub(text: str, old: str, new: str, boundary: bool) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    while True:
        j = text.find(old, i)
        if j < 0:
            break
        e = j + len(old)
        if boundary and j > 0 and (_alnum(text[j - 1]) or text[j - 1] in "-_"):
            out.append(text[i : j + 1])  # not the start of a match: look one character on
            i = j + 1
            continue
        keep = boundary and (
            (e < n and (_alnum(text[e]) or text[e] == "-"))
            or (e + 1 < n and text[e] == "." and _alnum(text[e + 1]))
        )
        # A match left alone for what follows it is used up: none starts inside it.
        out += [text[i:e]] if keep else [text[i:j], new]
        i = e
    out.append(text[i:])
    return "".join(out)


def _split_rest(rest: str) -> tuple[str, str, str] | None:
    """(quote, value, tail) of the text after the first '=', or None."""
    if rest[:1] in ("'", '"'):
        q, k = rest[0], 1
        while k < len(rest):
            if q == '"' and rest[k] == "\\":
                k += 2
                continue
            if rest[k] == q:
                return q, rest[1:k], rest[k + 1 :]
            k += 1
        return None
    k = 0
    while k < len(rest):
        if rest[k].isspace():
            m = k
            while m < len(rest) and rest[m].isspace():
                m += 1
            if m < len(rest) and rest[m] == "#":
                return "", rest[:k], rest[k:]
            k = m
        else:
            k += 1
    return "", rest, ""


def _expected(
    o: str, old: str, new: str, keys: set[str] | None, inc: bool, boundary: bool
) -> str | None:
    s = o.strip()
    if s == "":
        return o
    if s.startswith("#"):
        return ref_sub(o, old, new, boundary) if inc else o
    i = o.find("=")
    if i < 0 or not o[:i].split():
        return None
    head, key = o[: i + 1], o[:i].split()[-1]
    parts = _split_rest(o[i + 1 :])
    if parts is None:
        return None
    q, value, tail = parts
    if keys is not None and key not in keys:
        return o
    nt = ref_sub(tail, old, new, boundary) if inc else tail
    return head + q + ref_sub(value, old, new, boundary) + q + nt


def _same_structure(
    x: str, y: str, old: str, new: str, keys: set[str] | None, inc: bool, boundary: bool
) -> bool:
    """Re-split the RESULT line and require the same quote, value span and
    inline-comment boundary as the original (with only value/comment text
    replaced). Catches a NEW that turns value text into a comment or vice versa."""
    s = x.strip()
    if s == "" or s.startswith("#"):
        return y.strip() == "" if s == "" else y.strip().startswith("#")
    i, j = x.find("="), y.find("=")
    px, py = _split_rest(x[i + 1 :]), _split_rest(y[j + 1 :])
    if px is None or py is None:
        return False
    if not py[0] and py[1].startswith("#") and not px[1].startswith("#"):
        return False  # some parsers read an unquoted leading '#' as a comment
    key = x[:i].split()[-1]
    if keys is not None and key not in keys:
        return px == py
    exp_tail = ref_sub(px[2], old, new, boundary) if inc else px[2]
    return (py[0], py[1], py[2]) == (px[0], ref_sub(px[1], old, new, boundary), exp_tail)


def verify(
    orig: bytes,
    result: bytes,
    old: str,
    new: str,
    keys: set[str] | None,
    include_comments: bool,
    word_boundary: bool,
) -> list[str]:
    probs: list[str] = []
    if orig.startswith(_BOM) != result.startswith(_BOM):
        probs.append("BOM changed")
    try:
        a = orig.removeprefix(_BOM).decode("utf-8").split("\n")
        b = result.removeprefix(_BOM).decode("utf-8").split("\n")
    except UnicodeDecodeError:
        return probs + ["not valid UTF-8"]
    if len(a) != len(b):
        return probs + [f"line count changed ({len(a)} -> {len(b)})"]
    for no, (x, y) in enumerate(zip(a, b, strict=True), start=1):
        if x.endswith("\r") != y.endswith("\r"):
            probs.append(f"line {no}: line ending changed")
            continue
        x, y = x.removesuffix("\r"), y.removesuffix("\r")
        exp = _expected(x, old, new, keys, include_comments, word_boundary)
        if exp is None:
            probs.append(f"line {no}: unrecognised structure in original")
        elif y != exp:
            probs.append(f"line {no}: differs from expected (outside/other than targeted OLD->NEW)")
        elif not _same_structure(x, y, old, new, keys, include_comments, word_boundary):
            probs.append(f"line {no}: value/comment structure of the result differs from original")
    return probs

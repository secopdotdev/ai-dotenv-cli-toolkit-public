"""Filesystem helpers: template discovery, atomic + mode-0600 writes, gitignore.

Secret-bearing files (.env, migrate.env) are always written 0600 and atomically
(temp file in the same dir + os.replace) so a crash never leaves a half-written
credential file.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

# Template filename candidates, in preference order. The first that exists in
# the target directory is used unless the caller names one explicitly.
TEMPLATE_CANDIDATES = (
    ".env.example",
    ".env.template",
    ".env.sample",
    ".env.dist",
    ".env.defaults",
    "env.example",
    "env.template",
    ".env.example.txt",
)

# gitignore entries this tool guarantees. Deliberately specific: never a broad
# `.env.*` glob (that would ignore the tracked template too).
GITIGNORE_REQUIRED = (
    ".env",
    "migrate.env",
    "*.env.bak",
    ".env.*.bak",  # reorg backups of .env.production and the like
    "*.pre-replace.bak",  # replace backup
    ".envtk-*.tmp",  # temp file of an interrupted write
)


def find_template(directory: Path, explicit: str | None = None) -> Path:
    """Return the env template path. Raises FileNotFoundError if none found."""
    if explicit:
        p = (directory / explicit) if not Path(explicit).is_absolute() else Path(explicit)
        if not p.is_file():
            raise FileNotFoundError(f"template not found: {p}")
        return p
    for name in TEMPLATE_CANDIDATES:
        p = directory / name
        if p.is_file():
            return p
    raise FileNotFoundError(
        f"no env template in {directory} (looked for: {', '.join(TEMPLATE_CANDIDATES)})"
    )


def write_secure(path: Path, content: str | bytes) -> str | None:
    """Rewrite an env file through write_secure_bytes(): a symlink is followed, not replaced,
    and an existing file keeps its owner. Returns the ownership warning, if any."""
    data = content.encode("utf-8") if isinstance(content, str) else content
    real = Path(os.path.realpath(path))
    try:
        st = os.stat(real)
    except FileNotFoundError:
        return write_secure_bytes(real, data)
    return write_secure_bytes(real, data, (st.st_uid, st.st_gid))


def ensure_gitignore(directory: Path, apply: bool, names: tuple[str, ...] = ()) -> list[str]:
    """Ensure GITIGNORE_REQUIRED entries exist in `directory/.gitignore`.

    `names` are further file names in `directory`, each ignored literally.

    Returns the list of entries that were missing (and added, when apply=True).
    Idempotent: an entry already present (exact line match) is left alone.
    """
    gi = directory / ".gitignore"
    existing_lines: set[str] = set()
    if gi.is_file():
        # Only compared and appended to, so bytes that are not UTF-8 pass through.
        text = gi.read_text(encoding="utf-8", errors="surrogateescape")
        existing_lines = {ln.strip() for ln in text.splitlines()}
    # Anchored and escaped, so a leading # or ! and any glob character are literal.
    literal = ["/" + re.sub(r"([\\*?\[\] ])", r"\\\1", n) for n in names]
    missing = [e for e in (*GITIGNORE_REQUIRED, *literal) if e not in existing_lines]
    if missing and apply:
        header = "" if not gi.is_file() else "\n"
        block = header + "# env-toolkit: never commit live secrets or the migration backup\n"
        block += "\n".join(missing) + "\n"
        with open(gi, "a", encoding="utf-8") as f:
            f.write(block)
    return missing


def ssh_run_python(ssh_host: str, script: str) -> tuple[bool, str, str]:
    """Run `script` as `python3 -` on `ssh_host` via stdin (never a shell-quoted
    argv — ssh concatenates argv into a single remote shell command string,
    which word-splits/breaks a multi-line snippet passed as an argument).

    Returns (ok, stdout, stderr_tail). `ssh_host` is a caller-supplied CLI
    argument; `ssh` runs from a fixed argv list (never shell=True) and is resolved
    on $PATH so this works across dev machines and CI.
    """
    r = subprocess.run(  # noqa: S603
        ["ssh", ssh_host, "python3", "-"],  # noqa: S607
        input=script, capture_output=True, text=True,
        errors="replace",  # a login banner need not be UTF-8
    )
    return r.returncode == 0, r.stdout, r.stderr.strip()[:500]


def write_secure_bytes(
    path: Path, data: bytes, owner: tuple[int, int] | None = None
) -> str | None:
    """Atomically write raw `data` to `path` with mode 0600 (byte-exact; fsync'd
    temp file and directory). If `owner` (uid, gid) is given and differs from the
    temp file's, try fchown; on failure the write still happens and a warning
    string is returned (never silent). Returns None when ownership is as wanted.
    NOTE: like any temp+rename write this breaks hardlinks."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".envtk-", suffix=".tmp")
    warn: str | None = None
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), stat.S_IRUSR | stat.S_IWUSR)  # 0600
            if owner is not None:
                st = os.fstat(f.fileno())
                if (st.st_uid, st.st_gid) != owner:
                    try:
                        os.fchown(f.fileno(), *owner)
                    except OSError:
                        warn = (
                            f"could not set owner/group {owner[0]}:{owner[1]} on {path} "
                            f"(file is {st.st_uid}:{st.st_gid})"
                        )
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return warn

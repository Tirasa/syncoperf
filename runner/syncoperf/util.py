# SPDX-License-Identifier: Apache-2.0
"""Small shared helpers (no third-party dependencies)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Sequence


class CommandError(RuntimeError):
    """A subprocess exited with a non-zero status."""

    def __init__(self, cmd: Sequence[str], returncode: int, stdout: str, stderr: str):
        self.cmd = list(cmd)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        rendered = " ".join(self.cmd)
        super().__init__(
            f"command failed with exit code {returncode}: {rendered}\n"
            f"--- stdout ---\n{stdout[-4000:]}\n--- stderr ---\n{stderr[-4000:]}"
        )


def log(message: str) -> None:
    stamp = dt.datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def warn(message: str) -> None:
    stamp = dt.datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] WARNING: {message}", file=sys.stderr, flush=True)


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(value: dt.datetime | None = None) -> str:
    value = value or utc_now()
    return value.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str) -> dt.datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Docker may emit nanoseconds; Python's fromisoformat accepts at most 6 digits
    # on some versions, so trim the fractional part to microseconds.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    return dt.datetime.fromisoformat(text)


def run(
    cmd: Sequence[str],
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
    capture: bool = True,
    stdin: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    timeout: float | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess:
    cmd = [str(part) for part in cmd]
    result = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        check=False,
        capture_output=capture and stdout is None and stderr is None,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        timeout=timeout,
        text=text,
    )
    if check and result.returncode != 0:
        raise CommandError(
            cmd,
            result.returncode,
            result.stdout if isinstance(result.stdout, str) else "",
            result.stderr if isinstance(result.stderr, str) else "",
        )
    return result


def which_maven(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    found = shutil.which("mvn")
    if found:
        return found
    candidates = []
    m2_home = os.environ.get("M2_HOME")
    if m2_home:
        candidates.append(Path(m2_home) / "bin" / "mvn")
    candidates.append(Path("/opt/apache-maven-3.10.2/bin/mvn"))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise FileNotFoundError("Maven not found; install Maven or set --maven / SYNCOPERF_MAVEN")


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path: Path, value: Any) -> None:
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, sort_keys=False)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def human_bytes(value: int | float | None) -> str:
    if value is None:
        return "n/a"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024.0 or unit == "TiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} TiB"


def human_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "n/a"
    total = int(round(float(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


_UNIT_BYTES = {
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}


def parse_docker_bytes(text: str) -> int | None:
    """Parse '123.4MiB', '1.5GiB', '512B' as printed by docker stats."""
    match = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)\s*", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).lower()
    factor = _UNIT_BYTES.get(unit)
    if factor is None:
        return None
    return int(number * factor)


def tail_text(text: str, lines: int = 400) -> str:
    return "\n".join(text.splitlines()[-lines:]) + ("\n" if text else "")


def safe_slug(value: str) -> str:
    """Filesystem-safe run id (no path separators or traversal)."""
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "-", value).strip("-._") or "run"
    if len(cleaned) > 80:
        suffix = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]
        cleaned = cleaned[:71].rstrip("-._") + "-" + suffix
    return cleaned


def docker_name(value: str) -> str:
    """Docker container/network/volume names cannot contain ':' or spaces.

    Docker's embedded DNS does not reliably resolve names longer than 63 characters, so
    long names are truncated with a stable hash suffix.
    """
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "-", value).lower().strip("-._") or "syncoperf"
    if len(cleaned) > 63:
        suffix = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]
        cleaned = cleaned[:54].rstrip("-._") + "-" + suffix
    return cleaned


def csv_list(value: str | Iterable[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [str(part).strip() for part in value if str(part).strip()]

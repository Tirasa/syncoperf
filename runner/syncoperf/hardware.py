# SPDX-License-Identifier: Apache-2.0
"""Hardware and software fingerprint for reproducible result pages."""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import Settings
from .docker import Docker
from .util import iso, run, which_maven


def _lscpu() -> dict[str, str]:
    try:
        result = run(["lscpu", "-J"], check=False, capture=True)
        if result.returncode == 0:
            payload = json.loads(result.stdout)
            return {
                entry["field"].rstrip(":"): entry.get("data", "")
                for entry in payload.get("lscpu", [])
            }
    except (FileNotFoundError, json.JSONDecodeError, subprocess.SubprocessError):
        pass
    return {}


def _read_os_release() -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                result[key] = value.strip().strip('"')
    except OSError:
        pass
    return result


def _mem_total_bytes() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _command_output(cmd: list[str]) -> str | None:
    try:
        result = run(cmd, check=False, capture=True)
        if result.returncode != 0:
            return None
        text = (result.stdout or "") + (result.stderr or "")
        return text.strip() or None
    except (FileNotFoundError, subprocess.SubprocessError):
        return None


def collect_hardware() -> dict[str, Any]:
    lscpu = _lscpu()
    os_release = _read_os_release()
    governor = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    load = None
    try:
        load = list(os.getloadavg())
    except OSError:
        pass

    return {
        "hostname": socket.gethostname(),
        "capturedAt": iso(),
        "platform": platform.platform(),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "os": {
            "name": os_release.get("PRETTY_NAME") or platform.system(),
            "id": os_release.get("ID"),
            "version": os_release.get("VERSION_ID"),
        },
        "cpu": {
            "model": lscpu.get("Model name") or platform.processor(),
            "architecture": lscpu.get("Architecture"),
            "sockets": lscpu.get("Socket(s)"),
            "coresPerSocket": lscpu.get("Core(s) per socket"),
            "threadsPerCore": lscpu.get("Thread(s) per core"),
            "logicalCpus": os.cpu_count(),
            "maxMhz": lscpu.get("CPU max MHz"),
            "minMhz": lscpu.get("CPU min MHz"),
            "governor": governor,
            "numaNodes": lscpu.get("NUMA node(s)"),
        },
        "memoryBytes": _mem_total_bytes(),
        "loadAverage": load,
        "diskFreeBytes": shutil.disk_usage("/").free,
        "python": sys.version.split()[0],
    }


def collect_software(settings: Settings, docker: Docker) -> dict[str, Any]:
    images: dict[str, Any] = {}
    for name, tag in settings.images.items():
        info = docker.image_info(tag)
        if info is None:
            images[name] = {"tag": tag, "present": False}
        else:
            images[name] = {
                "tag": tag,
                "present": True,
                "id": info.get("Id"),
                "repoDigests": info.get("RepoDigests", []),
                "sizeBytes": info.get("Size"),
                "created": info.get("Created"),
                "labels": (info.get("Config") or {}).get("Labels"),
            }

    maven = None
    try:
        maven_path = which_maven(settings.maven)
        maven = _command_output([maven_path, "-v"])
    except FileNotFoundError:
        maven = None

    docker_info = docker.info()
    return {
        "docker": docker.version(),
        "dockerInfo": {
            key: docker_info.get(key)
            for key in ("ServerVersion", "CgroupDriver", "CgroupVersion", "Driver", "OperatingSystem")
        },
        "java": _command_output(["java", "-version"]),
        "maven": maven,
        "python": sys.version.split()[0],
        "git": _command_output(["git", "rev-parse", "HEAD"]),
        "images": images,
    }

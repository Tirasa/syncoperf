# SPDX-License-Identifier: Apache-2.0
"""Thin wrapper around the Docker CLI (no SDK dependency)."""

import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from .util import CommandError, log, parse_docker_bytes, parse_iso, run, warn


class Docker:
    def __init__(self, *, verbose: bool = False) -> None:
        self.verbose = verbose

    def _run(
        self,
        args: List[str],
        *,
        check: bool = True,
        capture: bool = True,
        stdin: Any = None,
        stdout: Any = None,
        stderr: Any = None,
    ) -> subprocess.CompletedProcess:
        cmd = ["docker", *args]
        if self.verbose:
            log("$ " + " ".join(cmd))
        return run(
            cmd,
            check=check,
            capture=capture,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    # ------------------------------------------------------------------ images
    def image_info(self, tag: str) -> Optional[Dict[str, Any]]:
        result = self._run(
            ["image", "inspect", tag, "--format", "{{json .}}"],
            check=False,
        )
        if result.returncode != 0:
            return None
        return json.loads(result.stdout)

    def image_id(self, tag: str) -> str:
        info = self.image_info(tag)
        if info is None:
            raise RuntimeError(f"Docker image not found: {tag}")
        return info["Id"]

    def ensure_image(self, tag: str, *, pull: bool = False) -> Dict[str, Any]:
        info = self.image_info(tag)
        if info is not None:
            return info
        if not pull:
            raise RuntimeError(
                f"Docker image not found: {tag}\n"
                f"Run `make pull` or build/publish the image before benchmarking."
            )
        log(f"Pulling {tag}")
        self._run(["pull", tag], capture=False)
        info = self.image_info(tag)
        if info is None:
            raise RuntimeError(f"image still missing after pull: {tag}")
        return info

    def pull_image(self, tag: str) -> Dict[str, Any]:
        return self.ensure_image(tag, pull=True)

    # ---------------------------------------------------------------- networks
    def create_network(self, name: str) -> None:
        self._run(["network", "create", name], check=False)

    def remove_network(self, name: str) -> None:
        self._run(["network", "rm", name], check=False)

    # ----------------------------------------------------------------- volumes
    def create_volume(self, name: str) -> None:
        self._run(["volume", "create", name], check=False)

    def remove_volume(self, name: str) -> None:
        self._run(["volume", "rm", "-f", name], check=False)

    # -------------------------------------------------------------- containers
    def run_container(
        self,
        *,
        name: str,
        image: str,
        network: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        ports: Optional[List[Tuple[int, int]]] = None,
        cpus: Optional[Union[float, int]] = None,
        memory: Optional[str] = None,
        memory_swap: Optional[str] = None,
        cpuset: Optional[str] = None,
        command: Optional[List[str]] = None,
        volumes: Optional[List[Tuple[str, str]]] = None,
    ) -> str:
        args = ["run", "-d", "--name", name]
        if network:
            args += ["--network", network]
        for key, value in (env or {}).items():
            args += ["-e", f"{key}={value}"]
        for host_port, container_port in ports or []:
            args += ["-p", f"127.0.0.1:{host_port}:{container_port}"]
        if cpus:
            args += ["--cpus", str(cpus)]
        if memory:
            args += ["--memory", memory]
            args += ["--memory-swap", memory_swap or memory]
        if cpuset:
            args += ["--cpuset-cpus", cpuset]
        for source, target in volumes or []:
            args += ["-v", f"{source}:{target}"]
        args.append(image)
        if command:
            args += command
        result = self._run(args)
        container_id = result.stdout.strip()
        if not container_id:
            raise RuntimeError(f"docker run returned no container id for {name}")
        return container_id

    def inspect(self, name: str) -> Dict[str, Any]:
        result = self._run(["inspect", name, "--format", "{{json .}}"], check=False)
        if result.returncode != 0:
            raise RuntimeError(f"container not found: {name}")
        return json.loads(result.stdout)

    def state(self, name: str) -> Dict[str, Any]:
        return self.inspect(name).get("State", {})

    def running(self, name: str) -> bool:
        try:
            return bool(self.state(name).get("Running"))
        except RuntimeError:
            return False

    def started_at(self, name: str) -> float:
        state = self.state(name)
        value = state.get("StartedAt")
        if not value or value.startswith("0001-01-01"):
            raise RuntimeError(f"container has not started: {name}")
        return parse_iso(value).timestamp()

    def container_id(self, name: str) -> str:
        return self.inspect(name)["Id"]

    def logs(self, name: str) -> str:
        result = self._run(["logs", name], check=False)
        return (result.stdout or "") + (result.stderr or "")

    def write_logs(self, name: str, full_path: Path, tail_path: Path) -> str:
        text = self.logs(name)
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_text(text, encoding="utf-8", errors="replace")
        lines = text.splitlines()
        tail_path.write_text(
            "\n".join(lines[-500:]) + ("\n" if lines else ""),
            encoding="utf-8",
            errors="replace",
        )
        return text

    def stop(self, name: str, *, timeout: int = 30) -> None:
        self._run(["stop", "-t", str(timeout), name], check=False)

    def remove(self, name: str) -> None:
        self._run(["rm", "-f", name], check=False)

    def exec(
        self,
        name: str,
        command: List[str],
        *,
        check: bool = True,
        capture: bool = True,
        stdin: Any = None,
    ) -> subprocess.CompletedProcess:
        return self._run(["exec", "-i", name, *command], check=check, capture=capture, stdin=stdin)

    def wait_for_pg(self, name: str, user: str, database: str, timeout: float) -> None:
        """Wait for the final PostgreSQL server, not the temporary one used by initdb.

        The official image starts a temporary server while running init scripts, then stops it
        and starts the real one. ``pg_isready`` can succeed against the temporary server, so
        require several consecutive successful queries against the actual database.
        """
        deadline = time.monotonic() + timeout
        consecutive = 0
        last_error = ""
        while time.monotonic() < deadline:
            if not self.running(name):
                raise RuntimeError(f"PostgreSQL container exited before becoming ready: {name}")
            result = self.exec(
                name,
                ["pg_isready", "-U", user, "-d", database],
                check=False,
            )
            if result.returncode == 0:
                probe = self.exec(
                    name,
                    ["psql", "-U", user, "-d", database, "-tAc", "SELECT 1"],
                    check=False,
                )
                if probe.returncode == 0 and probe.stdout.strip() == "1":
                    consecutive += 1
                    if consecutive >= 3:
                        return
                else:
                    consecutive = 0
                    last_error = (probe.stderr or probe.stdout or "").strip()
            else:
                consecutive = 0
                last_error = (result.stderr or "").strip()
            time.sleep(0.5)
        raise TimeoutError(
            f"PostgreSQL did not become ready within {timeout}s; last error: {last_error}"
        )

    def pg_restore(self, name: str, dump_path: Path, user: str, database: str) -> None:
        log(f"Restoring {dump_path.name} into {name}")
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                with dump_path.open("rb") as handle:
                    self.exec(
                        name,
                        [
                            "pg_restore",
                            "-U",
                            user,
                            "-d",
                            database,
                            "--no-owner",
                            "--no-privileges",
                            "--clean",
                            "--if-exists",
                            "--exit-on-error",
                        ],
                        stdin=handle,
                    )
                return
            except CommandError as exc:
                last_error = exc
                transient = "shutting down" in exc.stderr or "does not exist" in exc.stderr
                if transient and attempt < 2:
                    time.sleep(2)
                    continue
                raise
        if last_error is not None:
            raise last_error

    def pg_dump(self, name: str, dump_path: Path, user: str, database: str) -> None:
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        log(f"Dumping {database} from {name} to {dump_path}")
        with dump_path.open("wb") as handle:
            result = self._run(
                ["exec", name, "pg_dump", "-U", user, "-Fc", database],
                check=False,
                capture=False,
                stdout=handle,
                stderr=subprocess.PIPE,
            )
        if result.returncode != 0:
            raise CommandError(
                ["docker", "exec", name, "pg_dump"],
                result.returncode,
                "",
                result.stderr or "",
            )

    def psql(self, name: str, sql: str, user: str, database: str) -> str:
        result = self.exec(
            name,
            ["psql", "-U", user, "-d", database, "-v", "ON_ERROR_STOP=1", "-tAc", sql],
        )
        return result.stdout.strip()

    def syncope_user_count(self, name: str, user: str, database: str) -> int:
        # 4.1 (OpenJPA) and 5.0 (Hibernate) may use different table-name casing; resolve it
        # from the catalog instead of hardcoding one spelling.
        table = self.psql(
            name,
            "SELECT table_name FROM information_schema.tables "
            "WHERE lower(table_name) = 'syncopeuser' LIMIT 1",
            user,
            database,
        )
        if not table:
            return -1
        value = self.psql(name, f'SELECT count(*) FROM "{table}"', user, database)
        return int(value)

    def vacuum_analyze(self, name: str, user: str, database: str) -> None:
        log(f"VACUUM (ANALYZE) on {name}")
        # VACUUM cannot run inside a transaction block; psql -c sends each string as one.
        self.psql(name, "VACUUM (ANALYZE)", user, database)
        self.psql(name, "CHECKPOINT", user, database)

    # ------------------------------------------------------------- measurements
    def stats(self, name: str) -> Tuple[Optional[int], Optional[float]]:
        result = self._run(
            ["stats", "--no-stream", "--format", "{{.MemUsage}}|{{.CPUPerc}}", name],
            check=False,
        )
        if result.returncode != 0:
            return None, None
        parts = result.stdout.strip().split("|")
        if not parts:
            return None, None
        memory = parse_docker_bytes(parts[0].split("/")[0])
        cpu = None
        if len(parts) > 1:
            match = re.search(r"([0-9]+(?:\.[0-9]+)?)", parts[1])
            if match:
                cpu = float(match.group(1))
        return memory, cpu

    def cgroup_dir(self, name: str) -> Optional[Path]:
        try:
            cid = self.container_id(name)
        except RuntimeError:
            return None
        candidates = [
            Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope"),
            Path(f"/sys/fs/cgroup/docker/{cid}"),
            Path(f"/sys/fs/cgroup/memory/docker/{cid}"),
            Path(f"/sys/fs/cgroup/cpu/docker/{cid}"),
        ]
        for candidate in candidates:
            if candidate.is_dir():
                return candidate
        for root in (Path("/sys/fs/cgroup/system.slice"), Path("/sys/fs/cgroup")):
            if not root.is_dir():
                continue
            for child in root.glob(f"*{cid[:20]}*"):
                if child.is_dir():
                    return child
        return None

    @staticmethod
    def _read_int(path: Path) -> Optional[int]:
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    def memory_current(self, cgroup: Optional[Path]) -> Optional[int]:
        if cgroup is None:
            return None
        for name in ("memory.current", "memory.usage_in_bytes"):
            value = self._read_int(cgroup / name)
            if value is not None:
                return value
        return None

    def memory_peak(self, cgroup: Optional[Path]) -> Optional[int]:
        if cgroup is None:
            return None
        for name in ("memory.peak", "memory.max_usage_in_bytes"):
            value = self._read_int(cgroup / name)
            if value is not None:
                return value
        return None

    def cpu_usage_usec(self, cgroup: Optional[Path]) -> Optional[int]:
        if cgroup is None:
            return None
        stat = cgroup / "cpu.stat"
        try:
            for line in stat.read_text(encoding="utf-8").splitlines():
                if line.startswith("usage_usec "):
                    return int(line.split()[1])
        except OSError:
            pass
        # cgroup v1: nanoseconds
        value = self._read_int(cgroup / "cpuacct.usage")
        if value is not None:
            return value // 1000
        return None

    # ------------------------------------------------------------------ misc
    def version(self) -> str:
        result = self._run(["version", "--format", "{{.Server.Version}}"], check=False)
        return result.stdout.strip() if result.returncode == 0 else "unknown"

    def info(self) -> Dict[str, Any]:
        result = self._run(["info", "--format", "{{json .}}"], check=False)
        if result.returncode != 0:
            return {}
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            return {}

    def image_size(self, tag: str) -> Optional[int]:
        info = self.image_info(tag)
        return int(info["Size"]) if info and info.get("Size") is not None else None

    @staticmethod
    def port_in_use(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            return sock.connect_ex(("127.0.0.1", port)) == 0


def cleanup(
    docker: Docker,
    *,
    core_name: Optional[str] = None,
    pg_name: Optional[str] = None,
    network: Optional[str] = None,
    volume: Optional[str] = None,
    keep: bool = False,
) -> None:
    if keep:
        if core_name or pg_name:
            warn(
                "keeping containers for inspection: "
                + ", ".join(name for name in (core_name, pg_name) if name)
            )
        return
    if core_name:
        docker.stop(core_name)
        docker.remove(core_name)
    if pg_name:
        docker.stop(pg_name)
        docker.remove(pg_name)
    if volume:
        docker.remove_volume(volume)
    if network:
        docker.remove_network(network)

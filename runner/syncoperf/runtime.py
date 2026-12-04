# SPDX-License-Identifier: Apache-2.0
"""Docker runtime helpers shared by seeding and benchmarking."""

import math
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import Settings
from .docker import Docker
from .util import log


def core_env(settings: Settings, pg_name: str, variant: str) -> Dict[str, str]:
    variant_config = settings.variant(variant)
    env = dict(settings.core.get("env", {}))
    env.update(variant_config.get("env", {}))
    env["DB_URL"] = f"jdbc:postgresql://{pg_name}:5432/syncope?stringtype=unspecified"
    env["DB_USER"] = settings.postgres.get("user", "syncope")
    env["DB_PASSWORD"] = settings.postgres.get("password", "syncope")
    env.setdefault("DB_POOL_MAX", "100")
    env.setdefault("DB_POOL_MIN", "25")
    # The self-keymaster client authenticates with the same admin credentials used by the
    # harness. Keep these in sync when a custom image is built with a different admin password.
    env["KEYMASTER_USERNAME"] = settings.admin_user
    env["KEYMASTER_PASSWORD"] = settings.admin_password
    if variant_config.get("runtime", "jvm") == "jvm":
        env["JAVA_OPTS"] = settings.core.get("jvmOpts", "")
    return env


def start_postgres(
    docker: Docker,
    settings: Settings,
    *,
    name: str,
    network: str,
    volume: str,
) -> None:
    postgres = settings.postgres
    docker.create_volume(volume)
    command = []
    for key, value in postgres.get("settings", {}).items():
        command += ["-c", f"{key}={value}"]
    docker.run_container(
        name=name,
        image=settings.images["postgres"],
        network=network,
        env={
            "POSTGRES_DB": "syncope",
            "POSTGRES_USER": postgres.get("user", "syncope"),
            "POSTGRES_PASSWORD": postgres.get("password", "syncope"),
        },
        cpus=postgres.get("cpus"),
        memory=postgres.get("memory"),
        memory_swap=postgres.get("memorySwap"),
        cpuset=postgres.get("cpuset"),
        # PostgreSQL 18+ images use major-version-specific directories and expect the
        # volume at /var/lib/postgresql (not /var/lib/postgresql/data).
        volumes=[(volume, "/var/lib/postgresql")],
        command=command,
    )
    docker.wait_for_pg(
        name,
        postgres.get("user", "syncope"),
        "syncope",
        settings.pg_ready_timeout,
    )


def start_core(
    docker: Docker,
    settings: Settings,
    *,
    name: str,
    network: str,
    pg_name: str,
    variant: str,
) -> None:
    core = settings.core
    docker.run_container(
        name=name,
        image=settings.variant(variant)["image"],
        network=network,
        env=core_env(settings, pg_name, variant),
        ports=[(settings.port, 8080)],
        cpus=core.get("cpus"),
        memory=core.get("memory"),
        memory_swap=core.get("memorySwap"),
        cpuset=core.get("cpuset"),
    )


class ResourceSampler(threading.Thread):
    """Periodically sample container memory/CPU; cgroup peak is preferred when available."""

    def __init__(self, docker: Docker, name: str, interval_seconds: float) -> None:
        super().__init__(name=f"resource-sampler-{name}", daemon=True)
        self.docker = docker
        self.container = name
        self.interval = max(0.2, interval_seconds)
        self.stop_event = threading.Event()
        self.samples: List[Tuple[float, Optional[int], Optional[float]]] = []
        self.cgroup = docker.cgroup_dir(name)
        self.cpu_start = docker.cpu_usage_usec(self.cgroup)
        self.started = time.monotonic()

    def run(self) -> None:
        while not self.stop_event.is_set():
            memory, cpu = self.docker.stats(self.container)
            self.samples.append((time.monotonic(), memory, cpu))
            self.stop_event.wait(self.interval)

    def stop(self) -> None:
        self.stop_event.set()
        self.join(timeout=15)

    def summary(self, image_size: Optional[int] = None) -> Dict[str, Any]:
        elapsed = max(0.001, time.monotonic() - self.started)
        cpu_end = self.docker.cpu_usage_usec(self.cgroup)
        avg_cpu_cores = None
        if self.cpu_start is not None and cpu_end is not None and cpu_end >= self.cpu_start:
            avg_cpu_cores = round((cpu_end - self.cpu_start) / 1_000_000.0 / elapsed, 3)
        elif self.samples:
            cpu_values = [cpu / 100.0 for _, _, cpu in self.samples if cpu is not None]
            if cpu_values:
                avg_cpu_cores = round(math.fsum(cpu_values) / len(cpu_values), 3)

        peak = self.docker.memory_peak(self.cgroup)
        sample_peak = max((memory for _, memory, _ in self.samples if memory is not None), default=None)
        if peak is None:
            peak = sample_peak

        return {
            "avgCpuCores": avg_cpu_cores,
            "peakMemoryBytes": peak,
            "peakSampledMemoryBytes": sample_peak,
            "samples": len(self.samples),
            "sampleIntervalSeconds": self.interval,
            "imageSizeBytes": image_size,
        }


def idle_memory(docker: Docker, name: str) -> Optional[int]:
    cgroup = docker.cgroup_dir(name)
    memory = docker.memory_current(cgroup)
    if memory is None:
        memory, _ = docker.stats(name)
    return memory


def log_variant_start(variant: str, image: str, pg_name: str) -> None:
    log(f"Starting {variant} variant (image={image}, postgres={pg_name})")


def log_variant_end(variant: str) -> None:
    log(f"Finished {variant} variant")

# SPDX-License-Identifier: Apache-2.0
"""Create the reusable PostgreSQL dump used by both benchmark variants."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings
from .docker import Docker, cleanup
from .rest import SyncopeRest
from .runtime import log_variant_end, log_variant_start, start_core, start_postgres
from .util import (
    docker_name,
    ensure_dir,
    human_bytes,
    human_duration,
    log,
    read_json,
    sha256_file,
    warn,
    write_json,
)


@dataclass
class SeedInfo:
    key: str
    dump_path: Path
    meta: dict[str, Any]


def _short_image_id(image_id: str) -> str:
    return image_id.split(":", 1)[-1][:12]


def seed_fingerprint(settings: Settings) -> str:
    payload = {
        "prefix": settings.username_prefix,
        "emailDomain": settings.email_domain,
        "password": settings.user_password,
        "seedUsers": settings.seed_users,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def seed_key(settings: Settings, docker: Docker) -> str:
    jvm_id = _short_image_id(docker.image_id(settings.images["jvm"]))
    pg_id = _short_image_id(docker.image_id(settings.images["postgres"]))
    return f"{settings.profile}-{settings.seed_users}-{jvm_id}-{pg_id}-{seed_fingerprint(settings)}"


def ensure_seed(settings: Settings, docker: Docker) -> SeedInfo:
    for tag in (settings.images["jvm"], settings.images["postgres"]):
        docker.ensure_image(tag, pull=settings.pull)

    key = seed_key(settings, docker)
    ensure_dir(settings.seed_dir)
    dump_path = settings.seed_dir / f"{key}.dump"
    meta_path = settings.seed_dir / f"{key}.dump.json"
    meta = read_json(meta_path)

    if not settings.force_seed and meta and dump_path.is_file():
        if (
            meta.get("seedUsers") == settings.seed_users
            and meta.get("seedFingerprint") == seed_fingerprint(settings)
            and meta.get("jvmImageId") == docker.image_id(settings.images["jvm"])
            and meta.get("postgresImageId") == docker.image_id(settings.images["postgres"])
            and meta.get("dumpBytes") == dump_path.stat().st_size
            and meta.get("dumpSha256") == sha256_file(dump_path)
        ):
            log(f"Reusing seed dump {dump_path} ({human_bytes(dump_path.stat().st_size)})")
            return SeedInfo(key=key, dump_path=dump_path, meta=meta)
        warn("cached seed dump does not match the current images or profile; regenerating it")

    log(f"Creating seed dump {dump_path.name}")
    meta = run_seed(settings, docker, key=key, dump_path=dump_path)
    write_json(meta_path, meta)
    return SeedInfo(key=key, dump_path=dump_path, meta=meta)


def run_seed(settings: Settings, docker: Docker, *, key: str, dump_path: Path) -> dict[str, Any]:
    network = docker_name(f"syncoperf-seed-{key}")
    volume = docker_name(f"syncoperf-seed-{key}-pgdata")
    pg_name = docker_name(f"syncoperf-seed-{key}-pg")
    core_name = docker_name(f"syncoperf-seed-{key}-core")
    log_dir = ensure_dir(settings.seed_dir / "logs")
    created_at = time.time()

    cleanup(docker, core_name=core_name, pg_name=pg_name, network=network, volume=volume, keep=False)
    docker.create_network(network)

    rest: SyncopeRest | None = None
    core_started = False
    try:
        start_postgres(docker, settings, name=pg_name, network=network, volume=volume)
        log_variant_start("jvm (seed)", settings.images["jvm"], pg_name)
        start_core(docker, settings, name=core_name, network=network, pg_name=pg_name, variant="jvm")
        core_started = True

        rest = SyncopeRest(
            f"http://127.0.0.1:{settings.port}/syncope/rest",
            settings.admin_user,
            settings.admin_password,
            username_prefix=settings.username_prefix,
            user_password=settings.user_password,
            email_domain=settings.email_domain,
        )
        log("Waiting for Syncope readiness (authenticated write probe)")
        rest.wait_self(settings.readiness_timeout)
        # The default content always has the built-in email schema; the probe adds any
        # additional mandatory attributes discovered from a 400 RequiredValuesMissing.
        probe = rest.probe_user(["email"], settings.readiness_timeout)
        attrs = probe.attrs
        schemas = rest.plain_schemas()
        schema_keys = sorted(schema.get("key", "") for schema in schemas)
        log(f"Seed attributes: {', '.join(attrs) if attrs else '(none)'}")

        def progress(done: int, total: int, elapsed: float) -> None:
            rate = done / elapsed if elapsed > 0 else 0.0
            log(f"Seeded {done}/{total} users ({rate:.1f}/s)")

        log(f"Seeding {settings.seed_users} users with {settings.seed['workers']} workers")
        result = rest.seed_users(
            settings.seed_users,
            attrs,
            int(settings.seed["workers"]),
            progress=progress,
        )
        log(
            f"Seeded {result.created} users in {human_duration(result.elapsed_seconds)} "
            f"({result.throughput:.1f}/s, skipped={result.skipped})"
        )

        count = rest.user_count()
        if count < settings.seed_users:
            raise RuntimeError(f"expected at least {settings.seed_users} users after seeding, found {count}")
        log(f"User count after seeding: {count}")
        pg_version = docker.psql(
            pg_name,
            "SELECT version()",
            settings.postgres.get("user", "syncope"),
            "syncope",
        )

        # Stop Core before the dump so no writes are in flight.
        docker.stop(core_name)
        core_started = False
        docker.write_logs(
            core_name,
            log_dir / "core.log",
            log_dir / "core-tail.log",
        )
        rest.close()
        rest = None

        docker.vacuum_analyze(
            pg_name,
            settings.postgres.get("user", "syncope"),
            "syncope",
        )

        temp_dump = dump_path.with_suffix(dump_path.suffix + ".tmp")
        docker.pg_dump(
            pg_name,
            temp_dump,
            settings.postgres.get("user", "syncope"),
            "syncope",
        )
        temp_dump.replace(dump_path)
        log(f"Seed dump written: {dump_path} ({human_bytes(dump_path.stat().st_size)})")

        return {
            "key": key,
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created_at)),
            "profile": settings.profile,
            "seedUsers": settings.seed_users,
            "seedFingerprint": seed_fingerprint(settings),
            "createdUsers": result.created,
            "userCount": count,
            "attrs": attrs,
            "schemaKeys": schema_keys,
            "durationSeconds": round(result.elapsed_seconds, 3),
            "throughput": round(result.throughput, 2),
            "workers": settings.seed["workers"],
            "jvmImage": settings.images["jvm"],
            "jvmImageId": docker.image_id(settings.images["jvm"]),
            "postgresImage": settings.images["postgres"],
            "postgresImageId": docker.image_id(settings.images["postgres"]),
            "postgresVersion": pg_version,
            "dumpBytes": dump_path.stat().st_size,
            "dumpSha256": sha256_file(dump_path),
        }
    except Exception:
        if rest is not None:
            rest.close()
        if core_started or docker.running(core_name):
            try:
                docker.write_logs(
                    core_name,
                    log_dir / "core.log",
                    log_dir / "core-tail.log",
                )
            except Exception:  # pragma: no cover - best effort diagnostics
                pass
        raise
    finally:
        log_variant_end("jvm (seed)")
        cleanup(
            docker,
            core_name=core_name,
            pg_name=pg_name,
            network=network,
            volume=volume,
            keep=settings.keep_containers,
        )

# SPDX-License-Identifier: Apache-2.0
"""Create reusable PostgreSQL dumps, one per Syncope version."""

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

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


class SeedInfo:
    __slots__ = ("key", "dump_path", "meta")

    def __init__(self, key: str, dump_path: Path, meta: Dict[str, Any]) -> None:
        self.key = key
        self.dump_path = dump_path
        self.meta = meta


def _short_image_id(image_id: str) -> str:
    return image_id.split(":", 1)[-1][:12]


def seed_fingerprint(settings: Settings, seed_variant_name: str) -> str:
    variant = settings.variant(seed_variant_name)
    payload = {
        "prefix": settings.username_prefix,
        "emailDomain": settings.email_domain,
        "password": settings.user_password,
        "seedUsers": settings.seed_users,
        "env": variant.get("env", {}),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def seed_key(settings: Settings, docker: Docker, seed_variant_name: str) -> str:
    seed_image = settings.variant(seed_variant_name)["image"]
    image_id = _short_image_id(docker.image_id(seed_image))
    pg_id = _short_image_id(docker.image_id(settings.images["postgres"]))
    return (
        f"{settings.profile}-{settings.seed_users}-{image_id}-{pg_id}-"
        f"{seed_fingerprint(settings, seed_variant_name)}"
    )


def ensure_seeds(settings: Settings, docker: Docker) -> Dict[str, SeedInfo]:
    """Ensure one dump per distinct seed variant, then map every run variant to its dump."""
    cache: Dict[str, SeedInfo] = {}
    result: Dict[str, SeedInfo] = {}
    for variant in settings.order:
        seed_variant = settings.seed_variant_for(variant)
        if seed_variant not in cache:
            cache[seed_variant] = ensure_seed(settings, docker, seed_variant)
        result[variant] = cache[seed_variant]
    return result


def ensure_seed(settings: Settings, docker: Docker, seed_variant_name: str) -> SeedInfo:
    variant = settings.variant(seed_variant_name)
    seed_image = variant["image"]
    for tag in (seed_image, settings.images["postgres"]):
        docker.ensure_image(tag, pull=settings.pull)

    key = seed_key(settings, docker, seed_variant_name)
    ensure_dir(settings.seed_dir)
    dump_path = settings.seed_dir / f"{key}.dump"
    meta_path = settings.seed_dir / f"{key}.dump.json"
    meta = read_json(meta_path)

    if not settings.force_seed and meta and dump_path.is_file():
        if (
            meta.get("seedVariant") == seed_variant_name
            and meta.get("seedUsers") == settings.seed_users
            and meta.get("seedFingerprint") == seed_fingerprint(settings, seed_variant_name)
            and meta.get("seedImageId") == docker.image_id(seed_image)
            and meta.get("postgresImageId") == docker.image_id(settings.images["postgres"])
            and meta.get("dumpBytes") == dump_path.stat().st_size
            and meta.get("dumpSha256") == sha256_file(dump_path)
        ):
            log(
                f"Reusing seed dump for {variant.get('label', seed_variant_name)}: "
                f"{dump_path} ({human_bytes(dump_path.stat().st_size)})"
            )
            return SeedInfo(key=key, dump_path=dump_path, meta=meta)
        warn(
            f"cached seed dump for {variant.get('label', seed_variant_name)} does not match "
            "the current image or profile; regenerating it"
        )

    log(f"Creating seed dump for {variant.get('label', seed_variant_name)}: {dump_path.name}")
    meta = run_seed(settings, docker, seed_variant_name=seed_variant_name, key=key, dump_path=dump_path)
    write_json(meta_path, meta)
    return SeedInfo(key=key, dump_path=dump_path, meta=meta)


def run_seed(
    settings: Settings,
    docker: Docker,
    *,
    seed_variant_name: str,
    key: str,
    dump_path: Path,
) -> Dict[str, Any]:
    variant = settings.variant(seed_variant_name)
    label = variant.get("label", seed_variant_name)
    seed_image = variant["image"]
    network = docker_name(f"syncoperf-seed-{key}")
    volume = docker_name(f"syncoperf-seed-{key}-pgdata")
    pg_name = docker_name(f"syncoperf-seed-{key}-pg")
    core_name = docker_name(f"syncoperf-seed-{key}-core")
    log_dir = ensure_dir(settings.seed_dir / "logs")
    created_at = time.time()

    cleanup(docker, core_name=core_name, pg_name=pg_name, network=network, volume=volume, keep=False)
    docker.create_network(network)

    rest: Optional[SyncopeRest] = None
    core_started = False
    try:
        start_postgres(docker, settings, name=pg_name, network=network, volume=volume)
        log_variant_start(f"{label} (seed)", seed_image, pg_name)
        start_core(
            docker,
            settings,
            name=core_name,
            network=network,
            pg_name=pg_name,
            variant=seed_variant_name,
        )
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
        # The default content has the built-in email schema; the probe adds any additional
        # mandatory attributes discovered from a 400 RequiredValuesMissing.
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
            "seedVariant": seed_variant_name,
            "label": label,
            "runtime": variant.get("runtime", "jvm"),
            "seedImage": seed_image,
            "seedImageId": docker.image_id(seed_image),
            "seedEnvKeys": sorted(variant.get("env", {}).keys()),
            "seedUsers": settings.seed_users,
            "seedFingerprint": seed_fingerprint(settings, seed_variant_name),
            "createdUsers": result.created,
            "userCount": count,
            "attrs": attrs,
            "schemaKeys": schema_keys,
            "durationSeconds": round(result.elapsed_seconds, 3),
            "throughput": round(result.throughput, 2),
            "workers": settings.seed["workers"],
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
        log_variant_end(f"{label} (seed)")
        cleanup(
            docker,
            core_name=core_name,
            pg_name=pg_name,
            network=network,
            volume=volume,
            keep=settings.keep_containers,
        )

# SPDX-License-Identifier: Apache-2.0
"""Benchmark orchestration: two variants, two fresh PostgreSQL containers, one dump."""

from __future__ import annotations

import datetime as dt
import gzip
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .docker import Docker, cleanup
from .hardware import collect_hardware, collect_software
from .logparser import read_gatling_log
from .metrics import compute_metrics
from .rest import SyncopeRest
from .runtime import (
    ResourceSampler,
    idle_memory,
    log_variant_end,
    log_variant_start,
    start_core,
    start_postgres,
)
from .seed import SeedInfo, ensure_seeds
from .util import (
    CommandError,
    docker_name,
    ensure_dir,
    human_bytes,
    human_duration,
    iso,
    log,
    run,
    safe_slug,
    tail_text,
    warn,
    which_maven,
    write_json,
)


def run_benchmarks(settings: Settings, docker: Docker) -> list[Path]:
    needed = {"postgres", *settings.variants}
    needed.update(settings.seed_variant_for(variant) for variant in settings.variants)
    for name in sorted(needed):
        docker.ensure_image(settings.images[name], pull=settings.pull)

    if docker.port_in_use(settings.port):
        raise RuntimeError(
            f"TCP port {settings.port} is already in use; stop the process or pass --port"
        )

    _ensure_gatling_built(settings)
    seeds = ensure_seeds(settings, docker)

    run_dirs: list[Path] = []
    for repetition in range(settings.repeat):
        order = list(settings.order)
        if settings.repeat > 1 and repetition % 2 == 1:
            order = list(reversed(order))
        run_id = _run_id(settings, repetition)
        log(f"=== Run {run_id} (order: {', '.join(order)}) ===")
        run_dirs.append(_run_once(settings, docker, seeds, run_id, order))
    return run_dirs


def _run_id(settings: Settings, repetition: int) -> str:
    base = settings.run_id or (
        dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + settings.profile
    )
    base = safe_slug(base)
    if settings.repeat > 1:
        return f"{base}-r{repetition + 1}"
    return base


def _run_once(
    settings: Settings,
    docker: Docker,
    seeds: dict[str, SeedInfo],
    run_id: str,
    order: list[str],
) -> Path:
    run_dir = ensure_dir(settings.results_dir / run_id)
    network = docker_name(f"syncoperf-{run_id}")
    started = iso()

    run_meta: dict[str, Any] = {
        "schemaVersion": 1,
        "runId": run_id,
        "startedAt": started,
        "finishedAt": None,
        "profile": settings.profile,
        "order": order,
        "hardware": collect_hardware(),
        "software": collect_software(settings, docker),
        "config": settings.public_dict(),
        "seeds": {variant: seeds[variant].meta for variant in order},
        "seed": seeds[order[0]].meta if order else {},
        "variants": {},
        "warnings": [],
    }
    write_json(run_dir / "run.json", run_meta)

    docker.create_network(network)
    try:
        for variant in order:
            variant_started = iso()
            try:
                summary = _run_variant(settings, docker, seeds[variant], run_id, network, variant)
            except Exception as exc:  # keep the other variant and a useful run.json
                warn(f"{variant} variant failed: {exc}")
                variant_config = settings.variant(variant)
                summary = {
                    "status": "error",
                    "variant": variant,
                    "label": variant_config.get("label", variant),
                    "runtime": variant_config.get("runtime", "jvm"),
                    "baseline": bool(variant_config.get("baseline")),
                    "image": variant_config["image"],
                    "startedAt": variant_started,
                    "finishedAt": iso(),
                    "error": str(exc),
                }
                run_meta["warnings"].append(f"{summary['label']} variant failed: {exc}")
            run_meta["variants"][variant] = summary
            write_json(run_dir / "run.json", run_meta)
    finally:
        if not settings.keep_containers:
            docker.remove_network(network)
        else:
            warn(f"keeping network {network}")

    run_meta["finishedAt"] = iso()
    for variant in order:
        summary = run_meta["variants"].get(variant, {})
        label = summary.get("label") or settings.variant(variant).get("label", variant)
        if summary.get("status") != "ok":
            run_meta["warnings"].append(f"{label} did not complete successfully")
            continue
        error_rate = float(summary.get("metrics", {}).get("requests", {}).get("errorRate", 0.0))
        if error_rate > settings.max_error_rate:
            run_meta["warnings"].append(
                f"{label} error rate {error_rate:.2%} exceeds {settings.max_error_rate:.2%}"
            )
        measured = float(summary.get("metrics", {}).get("measuredSeconds", 0.0))
        if measured < settings.measure_seconds * 0.8:
            run_meta["warnings"].append(
                f"{label} measured window was only {measured:.0f}s "
                f"(expected about {settings.measure_seconds}s)"
            )

    run_meta["valid"] = (
        len(run_meta["variants"]) == len(order)
        and all(summary.get("status") == "ok" for summary in run_meta["variants"].values())
        and all(
            float(summary.get("metrics", {}).get("requests", {}).get("errorRate", 0.0))
            <= settings.max_error_rate
            for summary in run_meta["variants"].values()
            if summary.get("status") == "ok"
        )
    )
    write_json(run_dir / "run.json", run_meta)
    log(f"Run written to {run_dir / 'run.json'}")
    return run_dir


def _run_variant(
    settings: Settings,
    docker: Docker,
    seed: SeedInfo,
    run_id: str,
    network: str,
    variant: str,
) -> dict[str, Any]:
    variant_config = settings.variant(variant)
    label = variant_config.get("label", variant)
    image = variant_config["image"]
    runtime = variant_config.get("runtime", "jvm")
    variant_dir = ensure_dir(settings.results_dir / run_id / variant)
    pg_name = docker_name(f"syncoperf-{run_id}-{variant}-pg")
    core_name = docker_name(f"syncoperf-{run_id}-{variant}-core")
    volume = docker_name(f"syncoperf-{run_id}-{variant}-pgdata")
    rest: SyncopeRest | None = None
    sampler: ResourceSampler | None = None
    core_started = False

    cleanup(docker, core_name=core_name, pg_name=pg_name, volume=volume, keep=False)
    try:
        start_postgres(docker, settings, name=pg_name, network=network, volume=volume)
        docker.pg_restore(
            pg_name,
            seed.dump_path,
            settings.postgres.get("user", "syncope"),
            "syncope",
        )
        docker.vacuum_analyze(
            pg_name,
            settings.postgres.get("user", "syncope"),
            "syncope",
        )
        pg_version = docker.psql(
            pg_name,
            "SELECT version()",
            settings.postgres.get("user", "syncope"),
            "syncope",
        )
        restored_count = docker.syncope_user_count(
            pg_name,
            settings.postgres.get("user", "syncope"),
            "syncope",
        )
        if restored_count < 0:
            warn(f"could not determine the restored user count for {label}")
        elif restored_count < settings.seed_users:
            raise RuntimeError(
                f"restored database has {restored_count} users, expected at least {settings.seed_users}"
            )
        else:
            log(f"Restored database contains {restored_count} users")

        log_variant_start(label, image, pg_name)
        started_at = time.time()
        start_core(
            docker,
            settings,
            name=core_name,
            network=network,
            pg_name=pg_name,
            variant=variant,
        )
        core_started = True
        started_at = docker.started_at(core_name)

        rest = SyncopeRest(
            f"http://127.0.0.1:{settings.port}/syncope/rest",
            settings.admin_user,
            settings.admin_password,
            username_prefix=settings.username_prefix,
            user_password=settings.user_password,
            email_domain=settings.email_domain,
        )
        measure_start = time.time()
        self_elapsed = rest.wait_self(settings.readiness_timeout)
        self_at = measure_start + self_elapsed
        probe = rest.probe_user(list(seed.meta.get("attrs", ["email"])), settings.readiness_timeout)
        ready_at = time.time()
        startup_ms = round((ready_at - started_at) * 1000.0, 1)
        self_ms = round((self_at - started_at) * 1000.0, 1)
        log(
            f"{label} ready in {startup_ms / 1000.0:.2f}s "
            f"(self {self_ms / 1000.0:.2f}s, probe attempts {probe.attempts})"
        )

        attrs = probe.attrs
        if attrs != list(seed.meta.get("attrs", [])):
            warn(f"{label} probe attributes changed from {seed.meta.get('attrs')} to {attrs}")
        schemas = sorted(schema.get("key", "") for schema in rest.plain_schemas())

        startup = {
            "containerStartedAt": dt.datetime.fromtimestamp(started_at, dt.timezone.utc).isoformat(),
            "selfMs": self_ms,
            "readyMs": startup_ms,
            "probeAttempts": probe.attempts,
            "attrs": attrs,
            "schemas": schemas,
        }
        write_json(variant_dir / "startup.json", startup)

        log(f"Settling for {settings.settle_seconds}s before the idle memory read")
        time.sleep(settings.settle_seconds)
        idle_bytes = idle_memory(docker, core_name)
        log(f"{label} idle memory: {human_bytes(idle_bytes)}")

        sampler = ResourceSampler(docker, core_name, settings.resource_sample_interval)
        sampler.start()

        if settings.warmup_seconds > 0:
            log(f"{label} warm-up: {human_duration(settings.warmup_seconds)}")
            warmup_dir = _run_gatling(
                settings,
                variant_dir,
                phase="warmup",
                simulation="WarmupSimulation",
                duration_seconds=settings.warmup_seconds,
                attrs=attrs,
                base_url=f"http://127.0.0.1:{settings.port}/syncope/rest",
            )
            shutil.rmtree(warmup_dir, ignore_errors=True)
        else:
            log(f"{label} warm-up skipped (warmupSeconds=0)")

        log(f"{label} measured run: {human_duration(settings.measure_seconds)}")
        report_dir = _run_gatling(
            settings,
            variant_dir,
            phase="benchmark",
            simulation="BenchmarkSimulation",
            duration_seconds=settings.measure_seconds,
            attrs=attrs,
            base_url=f"http://127.0.0.1:{settings.port}/syncope/rest",
        )
        run_info, records = read_gatling_log(report_dir / "simulation.log")
        if not records:
            raise RuntimeError("Gatling produced no request records")
        metrics = compute_metrics(records, settings.measure_seconds)
        write_json(variant_dir / "metrics.json", metrics)
        _copy_report(report_dir, variant_dir / "gatling", settings.keep_raw_log)
        shutil.rmtree(report_dir, ignore_errors=True)

        sampler.stop()
        resources = sampler.summary(docker.image_size(image))
        resources["idleMemoryBytes"] = idle_bytes
        write_json(variant_dir / "resources.json", resources)

        final_count = rest.user_count()
        rest.close()
        rest = None

        docker.stop(core_name)
        core_started = False
        docker.write_logs(
            core_name,
            variant_dir / "server.log",
            variant_dir / "server-tail.log",
        )

        summary = {
            "status": "ok",
            "variant": variant,
            "label": label,
            "runtime": runtime,
            "baseline": bool(variant_config.get("baseline")),
            "seedVariant": seed.meta.get("seedVariant"),
            "seedKey": seed.key,
            "image": image,
            "imageId": docker.image_id(image),
            "startedAt": startup["containerStartedAt"],
            "finishedAt": iso(),
            "startup": startup,
            "resources": resources,
            "metrics": metrics,
            "postgresVersion": pg_version,
            "gatling": {
                "version": run_info.gatling_version,
                "simulation": run_info.simulation,
                "report": "gatling/index.html",
            },
            "userCountAfter": final_count,
        }
        write_json(variant_dir / "summary.json", summary)
        log_variant_end(label)
        return summary
    except Exception:
        if sampler is not None:
            try:
                sampler.stop()
            except Exception:
                pass
        if rest is not None:
            rest.close()
        if core_started or docker.running(core_name):
            try:
                docker.write_logs(
                    core_name,
                    variant_dir / "server.log",
                    variant_dir / "server-tail.log",
                )
            except Exception:
                pass
        raise
    finally:
        if sampler is not None and sampler.is_alive():
            sampler.stop()
        cleanup(
            docker,
            core_name=core_name,
            pg_name=pg_name,
            volume=volume,
            keep=settings.keep_containers,
        )
        if not settings.keep_containers:
            # PostgreSQL and Core are gone; the network is removed by _run_once.
            pass


def _ensure_gatling_built(settings: Settings) -> None:
    maven = which_maven(settings.maven)
    log("Compiling the Gatling workload")
    result = run(
        [maven, "-B", "-ntp", "-q", "-f", "gatling/pom.xml", "-DskipTests", "test-compile"],
        cwd=settings.project_root,
        check=False,
        capture=True,
        timeout=float(settings.benchmark.get("mavenTimeoutSeconds", 3600)),
    )
    if result.returncode != 0:
        raise CommandError(
            [maven, "test-compile"],
            result.returncode,
            result.stdout or "",
            result.stderr or "",
        )


def _run_gatling(
    settings: Settings,
    variant_dir: Path,
    *,
    phase: str,
    simulation: str,
    duration_seconds: int,
    attrs: list[str],
    base_url: str,
) -> Path:
    maven = which_maven(settings.maven)
    target = settings.project_root / "gatling" / "target" / "gatling"
    shutil.rmtree(target, ignore_errors=True)

    env = os.environ.copy()
    env.update(
        {
            "SYNCOPERF_BASE_URL": base_url,
            "SYNCOPERF_ADMIN_USER": settings.admin_user,
            "SYNCOPERF_ADMIN_PASSWORD": settings.admin_password,
            "SYNCOPERF_SEED_USERS": str(settings.seed_users),
            "SYNCOPERF_VUS": str(settings.virtual_users),
            "SYNCOPERF_DURATION_SECONDS": str(duration_seconds),
            "SYNCOPERF_THINK_TIME_MS": str(int(settings.scenarios["read"]["thinkTimeMs"])),
            "SYNCOPERF_LOGIN_THINK_TIME_MS": str(int(settings.scenarios["login"]["thinkTimeMs"])),
            "SYNCOPERF_ATTRS": ",".join(attrs),
            "SYNCOPERF_WEIGHTS": settings.effective_weights_percent(),
            "SYNCOPERF_USERNAME_PREFIX": settings.username_prefix,
            "SYNCOPERF_USER_PASSWORD": settings.user_password,
            "SYNCOPERF_EMAIL_DOMAIN": settings.email_domain,
            "SYNCOPERF_SEARCH_PAGE_SIZE": str(settings.search_page_size),
        }
    )

    log_path = variant_dir / f"gatling-{phase}.log"
    cmd = [
        maven,
        "-B",
        "-ntp",
        "-q",
        "-f",
        "gatling/pom.xml",
        "gatling:test",
        f"-Dgatling.simulationClass=org.apache.syncope.perf.{simulation}",
    ]
    log(f"Gatling {phase}: {simulation}")
    with log_path.open("w", encoding="utf-8") as handle:
        result = subprocess.run(
            cmd,
            cwd=str(settings.project_root),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=float(settings.benchmark.get("mavenTimeoutSeconds", 3600)),
        )
    if result.returncode != 0:
        raise CommandError(cmd, result.returncode, "", tail_text(log_path.read_text(encoding="utf-8"), 80))

    candidates = sorted(
        (path for path in target.glob("*") if path.is_dir()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise RuntimeError(f"Gatling did not produce a report directory under {target}")
    return candidates[0]


def _copy_report(source: Path, destination: Path, keep_raw_log: bool) -> None:
    shutil.rmtree(destination, ignore_errors=True)
    shutil.copytree(
        source,
        destination,
        ignore=shutil.ignore_patterns("simulation.log"),
    )
    if keep_raw_log:
        raw = source / "simulation.log"
        if raw.is_file():
            with raw.open("rb") as src, gzip.open(destination / "simulation.log.gz", "wb") as dst:
                shutil.copyfileobj(src, dst)

# SPDX-License-Identifier: Apache-2.0
"""Command-line entry point."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Set

from .benchmark import run_benchmarks
from .config import PROJECT_ROOT, Settings, load_settings
from .docker import Docker
from .seed import ensure_seeds
from .sitegen import build_site
from .util import iso, log, which_maven


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", help="path to benchmark.json")
    parser.add_argument("--profile", help="profile name (quick, standard, heavy)")
    parser.add_argument("--results-dir", help="results directory (default: results)")
    parser.add_argument("--seed-dir", help="seed cache directory (default: seed)")
    parser.add_argument("--run-id", help="base run id (default: UTC timestamp + profile)")
    parser.add_argument("--variants", help="comma-separated variants (default: all configured)")
    parser.add_argument("--order", help="comma-separated run order (default: config defaultOrder)")
    parser.add_argument("--repeat", type=int, help="repeat the pair of runs N times")
    parser.add_argument("--seed-users", type=int, help="override profile seedUsers")
    parser.add_argument("--vus", type=int, help="override profile virtualUsers")
    parser.add_argument("--warmup-seconds", type=int, help="override profile warmupSeconds")
    parser.add_argument("--measure-seconds", type=int, help="override profile measureSeconds")
    parser.add_argument("--settle-seconds", type=int, help="seconds between readiness and measurement")
    parser.add_argument("--think-time-ms", type=int, help="think time between read/search/CRUD requests")
    parser.add_argument("--login-think-time-ms", type=int, help="think time for the login scenario")
    parser.add_argument("--port", type=int, help="host port mapped to Core (default: 18080)")
    parser.add_argument("--pool-max", type=int, help="override DB_POOL_MAX (default: 100)")
    parser.add_argument("--pool-min", type=int, help="override DB_POOL_MIN (default: 25)")
    parser.add_argument("--admin-password", help="override admin password (or use SYNCOPERF_ADMIN_PASSWORD)")
    parser.add_argument("--max-error-rate", type=float, help="error-rate threshold for a valid run")
    parser.add_argument("--maven", help="path to the Maven executable")
    parser.add_argument("--keep-raw-log", action="store_true", help="keep a gzip of the binary Gatling log")
    parser.add_argument("--force-seed", action="store_true", help="regenerate the PostgreSQL dump")
    parser.add_argument("--pull", action="store_true", help="pull images that are missing locally")
    parser.add_argument("--keep", action="store_true", help="keep containers after the run for debugging")
    parser.add_argument("--skip-site", action="store_true", help="do not build the HTML site")
    parser.add_argument("--out", help="site output directory (default: build/site)")
    parser.add_argument("--print-config", action="store_true", help="print the effective configuration")
    parser.add_argument("--verbose", action="store_true", help="print Docker and Maven commands")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="syncoperf",
        description="Apache Syncope Core JVM vs Core Native performance harness",
    )
    parser.add_argument("--version", action="version", version="syncoperf 1.0.0")
    sub = parser.add_subparsers(dest="command")
    for name, help_text in (
        ("check", "verify Docker, Java, Maven and the configured images"),
        ("seed", "create or reuse the PostgreSQL seed dump"),
        ("run", "run the selected variants"),
        ("all", "seed, run and build the site"),
        ("site", "build the static site from results/"),
    ):
        child = sub.add_parser(name, help=help_text)
        _add_common(child)
    return parser


def _check(settings: Settings, docker: Docker) -> int:
    problems: List[str] = []
    print(f"Project root: {PROJECT_ROOT}")
    print(f"Profile:      {settings.profile}")
    print(f"Results:      {settings.results_dir}")
    print(f"Seed cache:   {settings.seed_dir}")
    print()

    try:
        print(f"Docker:       {docker.version()}")
    except Exception as exc:
        problems.append(f"Docker: {exc}")

    java = shutil.which("java")
    if java:
        result = subprocess.run(
            [java, "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            check=False,
        )
        version = ((result.stdout or "") + (result.stderr or "")).splitlines()
        print(f"Java:         {version[0] if version else java}")
    else:
        problems.append("Java: not found on PATH")

    try:
        maven = which_maven(settings.maven)
        result = subprocess.run(
            [maven, "-v"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            check=False,
        )
        print(f"Maven:        {result.stdout.splitlines()[0] if result.stdout else maven}")
    except FileNotFoundError as exc:
        problems.append(str(exc))

    print(f"Python:       {sys.version.split()[0]}")
    if docker.port_in_use(settings.port):
        problems.append(f"TCP port {settings.port} is already in use (pass --port to change it)")
    else:
        print(f"Port {settings.port}:    free")
    print()

    for name, config in settings.variant_configs.items():
        print(
            f"Variant {name:12s}: {config.get('label', name)} "
            f"image={config['image']} seed={config.get('seedVariant', name)}"
        )
    print()

    for name, tag in settings.images.items():
        try:
            info = docker.ensure_image(tag, pull=settings.pull)
            print(f"Image {name:8s}: {tag} ({info['Id'][:19]})")
        except Exception as exc:
            problems.append(f"image {tag}: {exc}")

    if settings.print_config or getattr(settings, "print_config", False):
        print()
        print(json.dumps(settings.public_dict(), indent=2))

    if problems:
        print()
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    print("\nAll checks passed.")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.error("a command is required")
    try:
        settings = load_settings(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.print_config and args.command != "check":
        print(json.dumps(settings.public_dict(), indent=2))
        return 0

    docker = Docker(verbose=settings.verbose)
    try:
        if args.command == "check":
            return _check(settings, docker)

        if args.command == "seed":
            seeds = ensure_seeds(settings, docker)
            seen: Set[str] = set()
            for variant, seed in seeds.items():
                if seed.key in seen:
                    continue
                seen.add(seed.key)
                print(f"[{seed.meta.get('label', variant)}]")
                print(f"Seed dump: {seed.dump_path}")
                print(f"Seed key:  {seed.key}")
                print(f"Users:     {seed.meta.get('userCount')}")
                print(f"Attrs:     {', '.join(seed.meta.get('attrs', []))}")
                print()
            return 0

        if args.command == "run":
            run_dirs = run_benchmarks(settings, docker)
            for run_dir in run_dirs:
                print(f"Result: {run_dir}")
            return 0

        if args.command == "all":
            run_dirs = run_benchmarks(settings, docker)
            for run_dir in run_dirs:
                print(f"Result: {run_dir}")
            if not settings.skip_site:
                out = Path(args.out) if args.out else PROJECT_ROOT / "build" / "site"
                build_site(settings.results_dir, out, settings=settings)
                print(f"Site:   {out / 'index.html'}")
            return 0

        if args.command == "site":
            out = Path(args.out) if args.out else PROJECT_ROOT / "build" / "site"
            build_site(settings.results_dir, out, settings=settings)
            print(f"Site:   {out / 'index.html'}")
            return 0

        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if settings.verbose:
            import traceback

            traceback.print_exc()
        return 1

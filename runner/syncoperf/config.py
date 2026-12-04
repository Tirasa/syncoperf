# SPDX-License-Identifier: Apache-2.0
"""Configuration loading, profile merging and CLI overrides."""

import argparse
import copy
import json
import math
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from .util import csv_list

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "benchmark.json"

SCENARIO_ORDER = ("read", "search", "crud", "login")


def _allocate_vus(total: int, weights: Dict[str, float]) -> Dict[str, int]:
    """Largest-remainder allocation, matching the Java side."""
    positive = {name: max(0.0, float(weights.get(name, 0.0))) for name in SCENARIO_ORDER}
    # math.fsum is compensated and gives the same sum on every Python version. A plain
    # sum() differs between 3.6 (0.9999999999999999) and 3.12 (1.0) and would allocate
    # the leftover virtual user to a different scenario than the Gatling workload does.
    weight_sum = math.fsum(positive[name] for name in SCENARIO_ORDER)
    if weight_sum <= 0:
        positive = {name: 1.0 for name in SCENARIO_ORDER}
        weight_sum = float(len(SCENARIO_ORDER))

    exact = {name: positive[name] / weight_sum * total for name in SCENARIO_ORDER}
    allocated = {name: int(exact[name]) for name in SCENARIO_ORDER}
    remaining = total - sum(allocated.values())
    fractions = sorted(
        SCENARIO_ORDER,
        key=lambda name: (exact[name] - allocated[name]),
        reverse=True,
    )
    for index in range(remaining):
        allocated[fractions[index % len(fractions)]] += 1
    return allocated


class Settings:
    """Effective benchmark configuration."""

    def __init__(
        self,
        raw: Dict[str, Any],
        *,
        project_root: Path,
        profile: str,
        results_dir: Path,
        seed_dir: Path,
        variants: List[str],
        order: List[str],
        repeat: int,
        run_id: Optional[str],
        keep_raw_log: bool,
        force_seed: bool,
        pull: bool,
        keep_containers: bool,
        skip_site: bool,
        verbose: bool,
        maven: Optional[str],
        print_config: bool = False,
    ) -> None:
        self.raw = raw
        self.project_root = project_root
        self.profile = profile
        self.results_dir = results_dir
        self.seed_dir = seed_dir
        self.variants = variants
        self.order = order
        self.repeat = repeat
        self.run_id = run_id
        self.keep_raw_log = keep_raw_log
        self.force_seed = force_seed
        self.pull = pull
        self.keep_containers = keep_containers
        self.skip_site = skip_site
        self.verbose = verbose
        self.maven = maven
        self.print_config = print_config

        self.seed_users = int(raw["seedUsers"])
        self.virtual_users = int(raw["virtualUsers"])
        self.warmup_seconds = int(raw["warmupSeconds"])
        self.measure_seconds = int(raw["measureSeconds"])
        self.settle_seconds = int(raw.get("settleSeconds", raw.get("benchmark", {}).get("settleSeconds", 30)))

        self.scenarios: Dict[str, Dict[str, Any]] = raw["scenarios"]
        self.weights = {name: float(self.scenarios[name].get("weight", 0.0)) for name in SCENARIO_ORDER}
        self.scenario_vus = _allocate_vus(self.virtual_users, self.weights)

        self.variant_configs: Dict[str, Dict[str, Any]] = raw["variants"]
        self.core: Dict[str, Any] = raw["core"]
        self.postgres: Dict[str, Any] = raw["postgres"]
        self.admin: Dict[str, str] = raw["admin"]
        self.seed: Dict[str, Any] = raw["seed"]
        self.benchmark: Dict[str, Any] = raw["benchmark"]
        self.site: Dict[str, str] = raw.get("site", {})

        self.max_error_rate = float(self.benchmark.get("maxErrorRate", 0.01))
        self.readiness_timeout = int(self.benchmark.get("readinessTimeoutSeconds", 180))
        self.pg_ready_timeout = int(self.benchmark.get("pgReadyTimeoutSeconds", 90))
        self.resource_sample_interval = float(self.benchmark.get("resourceSampleIntervalSeconds", 2))
        self.search_page_size = int(self.benchmark.get("searchPageSize", 10))

        core_env = self.core.get("env", {})
        pool_max = int(core_env.get("DB_POOL_MAX", 100))
        pool_min = int(core_env.get("DB_POOL_MIN", 25))
        if pool_max < 1 or pool_min < 0 or pool_min > pool_max:
            raise ValueError(
                f"invalid database pool: DB_POOL_MAX={pool_max}, DB_POOL_MIN={pool_min}"
            )

        if self.seed_users < 1:
            raise ValueError("seedUsers must be >= 1")
        if self.virtual_users < 1:
            raise ValueError("virtualUsers must be >= 1")
        if self.warmup_seconds < 0 or self.measure_seconds < 1:
            raise ValueError("warmupSeconds must be >= 0 and measureSeconds must be >= 1")
        if not self.variants:
            raise ValueError("at least one variant is required")
        for variant in self.variants:
            if variant not in self.variant_configs:
                raise ValueError(f"unknown variant: {variant}")
        for name, config in self.variant_configs.items():
            if config.get("runtime", "jvm") not in ("jvm", "native"):
                raise ValueError(f"variant {name} has unsupported runtime: {config.get('runtime')}")
            seed_variant = config.get("seedVariant", name)
            if seed_variant not in self.variant_configs:
                raise ValueError(f"variant {name} references unknown seedVariant: {seed_variant}")
        if not self.order:
            raise ValueError("run order must not be empty")
        for variant in self.order:
            if variant not in self.variants:
                raise ValueError(f"order contains variant not selected: {variant}")

    @property
    def images(self) -> Dict[str, str]:
        result = {"postgres": self.raw["images"]["postgres"]}
        for name, config in self.variant_configs.items():
            result[name] = config["image"]
        return result

    def variant(self, name: str) -> Dict[str, Any]:
        return self.variant_configs[name]

    def seed_variant_for(self, name: str) -> str:
        return self.variant(name).get("seedVariant", name)

    @property
    def baseline_variant(self) -> str:
        for name in self.variants:
            if self.variant(name).get("baseline"):
                return name
        return self.variants[0]

    @property
    def port(self) -> int:
        return int(self.core["port"])

    @property
    def admin_user(self) -> str:
        return self.admin["username"]

    @property
    def admin_password(self) -> str:
        return str(self.admin.get("password", "password"))

    @property
    def username_prefix(self) -> str:
        return self.seed.get("usernamePrefix", "perf")

    @property
    def user_password(self) -> str:
        return self.seed.get("password", "password123")

    @property
    def email_domain(self) -> str:
        return self.seed.get("emailDomain", "example.com")

    def effective_weights_percent(self) -> str:
        return ",".join(
            f"{name}={self.weights[name] * 100:g}" for name in SCENARIO_ORDER if self.weights[name] > 0
        )

    def public_dict(self) -> Dict[str, Any]:
        """Configuration safe to store in results (secrets redacted)."""
        data = copy.deepcopy(self.raw)
        data["admin"] = {"username": self.admin["username"], "password": "***"}
        if isinstance(data.get("postgres"), dict):
            data["postgres"]["password"] = "***"
        if isinstance(data.get("seed"), dict) and "password" in data["seed"]:
            data["seed"]["password"] = "***"
        core_env = data.get("core", {}).get("env", {})
        for key in ("DB_PASSWORD", "KEYMASTER_PASSWORD", "ANONYMOUS_KEY"):
            if key in core_env:
                core_env[key] = "***"
        data["profile"] = self.profile
        data["seedUsers"] = self.seed_users
        data["virtualUsers"] = self.virtual_users
        data["warmupSeconds"] = self.warmup_seconds
        data["measureSeconds"] = self.measure_seconds
        data["settleSeconds"] = self.settle_seconds
        data["scenarioVus"] = self.scenario_vus
        return data


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_settings(args: argparse.Namespace) -> Settings:
    config_path = Path(args.config).resolve() if args.config else DEFAULT_CONFIG
    if not config_path.is_file():
        raise FileNotFoundError(f"configuration file not found: {config_path}")

    with config_path.open(encoding="utf-8") as handle:
        raw = json.load(handle)

    profile_name = args.profile or raw.get("defaultProfile", "standard")
    profiles = raw.get("profiles", {})
    if profile_name not in profiles:
        raise ValueError(f"unknown profile {profile_name!r}; available: {', '.join(sorted(profiles))}")

    merged = copy.deepcopy(raw)
    merged.pop("profiles", None)
    merged = _deep_merge(merged, profiles[profile_name])

    if args.seed_users is not None:
        merged["seedUsers"] = args.seed_users
    if args.vus is not None:
        merged["virtualUsers"] = args.vus
    if args.warmup_seconds is not None:
        merged["warmupSeconds"] = args.warmup_seconds
    if args.measure_seconds is not None:
        merged["measureSeconds"] = args.measure_seconds
    if args.settle_seconds is not None:
        merged["settleSeconds"] = args.settle_seconds
    if args.think_time_ms is not None:
        for scenario in SCENARIO_ORDER:
            merged["scenarios"][scenario]["thinkTimeMs"] = args.think_time_ms
    if args.login_think_time_ms is not None:
        merged["scenarios"]["login"]["thinkTimeMs"] = args.login_think_time_ms
    if args.port is not None:
        merged["core"]["port"] = args.port
    if args.pool_max is not None:
        merged.setdefault("core", {}).setdefault("env", {})["DB_POOL_MAX"] = str(args.pool_max)
    if args.pool_min is not None:
        merged.setdefault("core", {}).setdefault("env", {})["DB_POOL_MIN"] = str(args.pool_min)
    if args.admin_password is not None:
        merged["admin"]["password"] = args.admin_password
    elif os.environ.get("SYNCOPERF_ADMIN_PASSWORD"):
        merged["admin"]["password"] = os.environ["SYNCOPERF_ADMIN_PASSWORD"]
    if args.max_error_rate is not None:
        merged["benchmark"]["maxErrorRate"] = args.max_error_rate
    if args.maven is not None:
        merged["benchmark"]["mavenCommand"] = args.maven
    if args.keep_raw_log:
        merged["benchmark"]["keepRawLog"] = True

    configured_variants = list(merged["variants"].keys())
    if args.variants:
        variants = csv_list(args.variants)
        unknown = [name for name in variants if name not in configured_variants]
        if unknown:
            raise ValueError(
                f"unknown variant(s): {', '.join(unknown)}; configured: {', '.join(configured_variants)}"
            )
    else:
        variants = list(merged.get("defaultVariants", configured_variants))

    if args.order:
        requested_order = csv_list(args.order)
        unknown = [name for name in requested_order if name not in configured_variants]
        if unknown:
            raise ValueError(f"unknown variant(s) in --order: {', '.join(unknown)}")
        order = [name for name in requested_order if name in variants]
    else:
        order = [name for name in merged.get("defaultOrder", variants) if name in variants]
    for name in variants:
        if name not in order:
            order.append(name)

    results_dir = _resolve_path(args.results_dir or "results")
    seed_dir = _resolve_path(args.seed_dir or "seed")

    return Settings(
        merged,
        project_root=PROJECT_ROOT,
        profile=profile_name,
        results_dir=results_dir,
        seed_dir=seed_dir,
        variants=variants,
        order=order,
        repeat=max(1, args.repeat or 1),
        run_id=args.run_id,
        keep_raw_log=bool(args.keep_raw_log or merged["benchmark"].get("keepRawLog", False)),
        force_seed=bool(args.force_seed),
        pull=bool(args.pull),
        keep_containers=bool(args.keep),
        skip_site=bool(args.skip_site),
        verbose=bool(args.verbose),
        maven=args.maven or merged["benchmark"].get("mavenCommand"),
        print_config=bool(args.print_config),
    )


def _resolve_path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()

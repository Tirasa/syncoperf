# Apache Syncope performance harness: Core JVM vs Core Native

A reproducible benchmark that compares **Apache Syncope 5.0.0-SNAPSHOT Core** running on the
JVM with **Syncope Core Native** (GraalVM Native Image), against the same **PostgreSQL 19**
dataset.

The harness runs the two variants **sequentially**, each against its own fresh PostgreSQL 19
container restored from the **same database dump**, with the **same container CPU/memory
limits**, the **same Syncope configuration**, and the **same Gatling workload**.

Results are stored as JSON under `results/`, and a dependency-free Python generator produces a
static HTML site ready for GitHub Pages.

> **Status:** this is a benchmark harness, not a production deployment. It runs Syncope with
> `PRODUCTION_MODE=false` and the default `admin` / `password` credentials. Run it only on an
> isolated machine or network.

---

## What is measured

For each variant:

1. **Startup** — from container start to the first successful authenticated **write** (a probe
   user create/delete). This is stricter than "port is open": it waits for the content loader
   and the write path to be ready.
2. **Memory** — idle container memory after a settle period and peak container memory over the
   whole run.
3. **Throughput and latency** — a mixed REST workload:

   | Scenario | Default share | Operations |
   | --- | --- | --- |
   | `read` | 35% | `GET /users/{username}?details=false` |
   | `search` | 25% | `GET /users?realm=/&fiql=username==...&details=false` |
   | `crud` | 30% | `POST` → `GET` → `PATCH` → `DELETE` on a temporary user |
   | `login` | 10% | `POST /accessTokens/login` |

   The default profile uses **100,000 seeded users**, **50 concurrent virtual users**, a
   **3-minute warm-up**, and a **15-minute measured window**. See
   [`config/benchmark.json`](config/benchmark.json) for the exact profiles.

The native variant has no JVM heap. The JVM variant runs with a fixed 2 GiB heap inside a 4 GiB
container; both variants are limited to 4 CPUs. PostgreSQL is limited to 2 CPUs / 2 GiB and uses
the same settings for both runs.

---

## Architecture

```text
                       ┌──────────────────────────────┐
                       │ Gatling (Java DSL, Maven)     │
                       │ 50 virtual users, mixed REST │
                       └──────────────┬───────────────┘
                                      │ HTTP/JSON (Basic auth)
              ┌───────────────────────┴───────────────────────┐
              │                                               │
    ┌─────────▼──────────┐                        ┌───────────▼──────────┐
    │ Syncope Core (JVM) │                        │ Syncope Core Native  │
    │ apache/syncope     │                        │ apache/syncope-native│
    └─────────┬──────────┘                        └───────────┬──────────┘
              │                                               │
    ┌─────────▼──────────┐                        ┌───────────▼──────────┐
    │ PostgreSQL 19      │  (same dump restored)  │ PostgreSQL 19        │
    │ fresh container    │ ◀────────────────────▶ │ fresh container      │
    └────────────────────┘                        └──────────────────────┘
```

The runs are sequential: there is no CPU contention between the two Syncope instances. Each
variant gets a fresh database container and volume; the logical dataset is identical because it
comes from the same `pg_dump`.

---

## Prerequisites

- Linux host (the orchestrator records hardware details; macOS/Windows are not tested)
- Docker Engine (only the `docker` CLI is used; Compose is not required)
- Java 21+ and Maven 3.9+ (for Gatling)
- Python 3.11+ (standard library only)
- The two prebuilt images, by default:
  - `apache/syncope:5.0.0-SNAPSHOT`
  - `apache/syncope-native:5.0.0-SNAPSHOT`
  - `postgres:19-alpine`

This repository **does not build** the Syncope images. Build or publish them from the Syncope
source tree first, for example (in the Syncope checkout):

```bash
mvn -P 'skipTests,all'
mvn -pl docker/core -Pdocker -DskipTests package
mvn -pl docker/core-native -Pdocker,native -DskipTests package
```

Make sure both images come from the **same Syncope commit and configuration**. Do not compare a
standard JVM image with the FIT-only native image (`-Pnative-core-fit`): the harness restores the
database content produced by the JVM image, but the code and bundled resources would still
differ.

The default `mvn` on some machines is not on the non-interactive `PATH`. The runner looks for
`mvn`, then `$M2_HOME/bin/mvn`, then `/opt/apache-maven-3.10.2/bin/mvn`.

---

## Quick start

```bash
# 1. Verify tooling and images
make check

# 2. Pull the prebuilt images if they are not present locally
make pull

# 3. Seed the database once (100k users by default; ~30-45 minutes)
make seed

# 4. Run both variants (startup + 3 min warm-up + 15 min measured, per variant)
make bench

# 5. Build the static site locally into build/site
make site
```

A fast end-to-end smoke test (small dataset, short windows):

```bash
make smoke
```

`make smoke` uses the `quick` profile but with explicit small overrides; it is meant to validate
the plumbing, not to produce meaningful performance numbers.

### Useful commands

```bash
# Run only one variant
PYTHONPATH=runner python3 -m syncoperf run --variants native

# Run in the opposite order (mitigates drift between the two runs)
PYTHONPATH=runner python3 -m syncoperf run --order native,jvm

# Repeat both variants twice, alternating the order
PYTHONPATH=runner python3 -m syncoperf run --repeat 2

# Reproduce Syncope's stock pool (20/5) instead of the load-test default (100/25)
PYTHONPATH=runner python3 -m syncoperf run --pool-max 20 --pool-min 5

# Rebuild the site from existing results
make site

# Run the harness unit tests
make test

# Inspect effective configuration without touching Docker
PYTHONPATH=runner python3 -m syncoperf check --print-config
```

---

## Results layout

```text
results/
└── 20261202T170000Z-standard/
    ├── run.json                    # environment, config, both variants, warnings
    ├── jvm/
    │   ├── metrics.json            # normalized Gatling metrics
    │   ├── startup.json            # startup milestone and schema fingerprint
    │   ├── resources.json          # idle/peak memory and CPU
    │   ├── server-tail.log         # last lines of the Core log
    │   └── gatling/                # static Gatling HTML report
    └── native/
        └── ...
```

`run.json` is the source of truth for the site generator. It is written incrementally after each
variant, so a failed second run does not lose the first result.

The raw binary Gatling `simulation.log` is parsed and then **not committed** by default (it can
be tens of megabytes). Pass `--keep-raw-log` to keep a gzip-compressed copy under the variant
directory.

### Publishing to GitHub Pages

1. Create a GitHub repository and push this project:

   ```bash
   git init
   git add .
   git commit -m "Initial import of the Syncope performance harness"
   git branch -M main
   git remote add origin git@github.com:<owner>/<repo>.git
   git push -u origin main
   ```

2. In **Settings → Pages**, set **Source** to **GitHub Actions**.

   > If the repository previously used **Deploy from a branch**, GitHub keeps its own
   > `pages-build-deployment` workflow active. That workflow tries to Jekyll-build `docs/` and
   > fails when the folder is absent (`No such file or directory ... /docs`). It is **not** this
   > project's workflow. Switching the source to **GitHub Actions** stops it.

3. If **Actions → Publish results site** has no runs, open it and use **Run workflow**
   (`workflow_dispatch`). If the workflow is not listed at all, check
   **Settings → Actions → General** and allow the required actions.

4. Push a result:

   ```bash
   git add results/20261202T170000Z-standard
   git commit -m "Add standard benchmark result"
   git push
   ```

The [`pages.yml`](.github/workflows/pages.yml) workflow rebuilds the site from `results/` and
deploys it as a Pages artifact on every push that touches `results/`, `site/`, or the generator.

---

## Configuration

[`config/benchmark.json`](config/benchmark.json) contains:

- `profiles`: `quick`, `standard`, `heavy` (seed users, virtual users, warm-up/measurement
  seconds, settle time)
- `scenarios`: workload weights and per-scenario think time
- `images`: image references
- `core` / `postgres`: resource limits, DB pool sizes and PostgreSQL settings
- `admin`: benchmark credentials
- `seed`: parallel workers, username prefix, email domain

Command-line overrides (see `python3 -m syncoperf run --help`) take precedence over the profile.

The runner does **not** write the admin password into `results/`. `admin.password` must match
the admin password configured in the images; the stock `5.0.0-SNAPSHOT` images use `password`.
Use `SYNCOPERF_ADMIN_PASSWORD` to override it for images built with a different one.

### Fairness notes

- **Same logical database.** The seed dump is created once with the JVM image; each variant
  restores it into a fresh PostgreSQL 19 container. Schema, content, users, and audit history
  are identical at the start.
- **Same resources.** Both Core containers get the same `--cpus`, `--memory`, and
  `--memory-swap`. The JVM gets `-Xms2g -Xmx2g`; native has no heap. Both get the same
  PostgreSQL limits and settings.
- **Database pool.** The default run uses `poolMaxActive=100` and `poolMinIdle=25` (from
  `core.env`), applied identically to both variants. This is deliberately above Syncope's stock
  `20/5` so that the Hikari pool is not the bottleneck at 50 virtual users; it is a load-test
  setting, not a stock deployment. Override it with `--pool-max` / `--pool-min`; use
  `--pool-max 20 --pool-min 5` to reproduce the stock values. The effective values are recorded
  in `run.json` and shown on the run page.
- **Same workload.** Gatling connects to `127.0.0.1` and is the same JVM process for both runs.
  The 3-minute warm-up is discarded; the 15-minute measured window is parsed from Gatling's
  binary log.
- **Sequential runs.** A single host is used. If you run the two variants in parallel, CPU,
  memory bandwidth, and PostgreSQL will contend and the comparison is meaningless.
- **Order effects.** By default the JVM runs first, then native. Use `--order native,jvm` or
  `--repeat` to check for thermal/cache drift.
- **Client-side ceiling.** Gatling runs on the same host. On a small machine it can become the
  bottleneck. The recorded hardware and the measured request rate make this visible; for absolute
  numbers, run Gatling on a separate machine and point it at the target (not implemented out of
  the box, but the workload only needs `SYNCOPERF_BASE_URL`).
- **Audit is enabled.** Syncope writes audit events for the workload, as in a default
  deployment. This is intentional but does add write amplification. Both variants pay the same
  cost.
- **Scheduled jobs.** The default content includes the access-token and batch cleanup tasks
  (every 5 minutes). They run during both variants.

### Readiness and the health endpoint

The Syncope Docker images used here do not expose `/actuator/health` (it returns 404), and
`GET /users/self` can return 200 before the content loader has finished. The runner therefore
waits for a **probe user create/delete** to succeed. That is the startup milestone recorded in
`startup.json`.

### Seeding

The seeder creates `perf000000` … `perfNNNNNN` with `email` and, when the image content requires
them, `fullname`, `surname` and `userId`. It verifies the count, runs `VACUUM (ANALYZE)`, and dumps
the database with `pg_dump -Fc`. The dump is cached under `seed/` and keyed by the profile, seed
count, image IDs and seed settings. Delete `seed/` or pass `--force-seed` to regenerate it after
changing images or seed settings.

Seeding is the slowest part of the harness: the JVM image hashes a password and writes audit
events for every user, so 100k users typically take **30-45 minutes** on a laptop-class CPU. The
result is reused by every run until the images or the seed count change.

---

## Troubleshooting

- **`check` says an image is missing** — `make pull`, or set the image names in
  `config/benchmark.json` to locally built tags.
- **Port 18080 is in use** — change `core.port` in the config or pass `--port`.
- **The JVM image exits immediately** — inspect `results/<run>/jvm/server-tail.log`; the most
  common cause is a wrong `JAVA_OPTS` override or a missing `SPRING_PROFILES_ACTIVE`.
- **Native image exits immediately** — inspect the same log; native images need the glibc
  version of their build host and the bundled `lib*.so` files from the image.
- **A run is marked invalid** — check `warnings` in `run.json`; an error rate above 1% usually
  means the target or the load generator is saturated, not that one Core variant is "wrong".
- **`pages-build-deployment` fails with `No such file or directory ... /docs`** — this is
  GitHub's legacy Pages build, not the project's `Publish results site` workflow. Set
  **Settings → Pages → Source** to **GitHub Actions**, then run the `Publish results site`
  workflow manually once.
- **`Publish results site` is not listed or never runs** — check
  **Settings → Actions → General** and allow the required actions; then use
  **Run workflow** on the `Publish results site` workflow.

---

## License

Licensed under the Apache License, Version 2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).

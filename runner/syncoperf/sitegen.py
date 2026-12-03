# SPDX-License-Identifier: Apache-2.0
"""Static HTML site generator (standard library only)."""

from __future__ import annotations

import html
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT, Settings
from .util import ensure_dir, human_bytes, human_duration, iso, read_json, write_json

CHART_JS = "https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"
PALETTE = ["#2457d6", "#0b8f6a", "#b26a00", "#7b4fbf", "#c2410c", "#0e7490"]
DEFAULT_LABELS = {"jvm": "JVM", "native": "Native"}
DEFAULT_RUNTIMES = {"native": "native"}


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _num(value: Any, digits: int = 0) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _ms(value: Any) -> str:
    if value is None:
        return "n/a"
    value = float(value)
    if value < 10:
        return f"{value:.1f} ms"
    return f"{value:,.0f} ms"


def _seconds(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.2f} s"


def _pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) * 100:,.2f}%"


def _mib(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) / (1024 * 1024):,.1f} MiB"


def _date(value: Any) -> str:
    if not value:
        return "n/a"
    try:
        text = str(value).replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        return parsed.strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return str(value)


def _delta(native: Any, jvm: Any, *, higher_is_better: bool) -> str:
    if native is None or jvm is None:
        return '<span class="delta neutral">n/a</span>'
    try:
        native_value = float(native)
        jvm_value = float(jvm)
    except (TypeError, ValueError):
        return '<span class="delta neutral">n/a</span>'
    if jvm_value == 0:
        return '<span class="delta neutral">n/a</span>'
    change = (native_value - jvm_value) / jvm_value * 100.0
    good = change >= 0 if higher_is_better else change <= 0
    css = "good" if good else "bad"
    if abs(change) < 0.05:
        css = "neutral"
    sign = "+" if change > 0 else ""
    return f'<span class="delta {css}">{sign}{change:.1f}%</span>'


def _badge(valid: bool | None) -> str:
    if valid is None:
        return '<span class="pill warn">unknown</span>'
    if valid:
        return '<span class="pill good">valid</span>'
    return '<span class="pill bad">check warnings</span>'


def _page(
    *,
    title: str,
    body: str,
    base: str,
    description: str,
    chart_data: dict[str, Any] | None = None,
) -> str:
    chart_scripts = ""
    if chart_data is not None:
        payload = json.dumps(chart_data, separators=(",", ":")).replace("</", "<\\/")
        chart_scripts = (
            f'<script>window.SYNCOPERF = {payload};</script>'
            f'<script src="{CHART_JS}"></script>'
            f'<script src="{base}assets/site.js"></script>'
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title>
<meta name="description" content="{_e(description)}">
<link rel="icon" href="{base}assets/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{base}assets/style.css">
</head>
<body>
<header class="site">
  <div class="wrap bar">
    <a class="brand" href="{base}index.html">
      <span class="mark">SP</span>
      <span>Syncope perf</span>
    </a>
    <nav class="links">
      <a href="{base}index.html">Results</a>
      <a href="{base}methodology.html">Methodology</a>
    </nav>
  </div>
</header>
<main class="wrap">
{body}
</main>
<footer class="site">
  <div class="wrap">
    Apache Syncope performance harness. Results are stored as JSON in <code>results/</code> and
    rendered by <code>runner/syncoperf/sitegen.py</code>. Apache Syncope is a trademark of
    The Apache Software Foundation.
  </div>
</footer>
{chart_scripts}
</body>
</html>
"""


def _variant(run: dict[str, Any], name: str) -> dict[str, Any]:
    return run.get("variants", {}).get(name, {}) or {}


def _variant_names(run: dict[str, Any]) -> list[str]:
    return list(run.get("variants", {}).keys())


def _ok_variant_names(run: dict[str, Any]) -> list[str]:
    return [name for name in _variant_names(run) if _variant(run, name).get("status") == "ok"]


def _variant_label(run: dict[str, Any], name: str) -> str:
    variant = _variant(run, name)
    configured = run.get("config", {}).get("variants", {}).get(name, {})
    return variant.get("label") or configured.get("label") or DEFAULT_LABELS.get(name, name)


def _variant_runtime(run: dict[str, Any], name: str) -> str:
    variant = _variant(run, name)
    configured = run.get("config", {}).get("variants", {}).get(name, {})
    return variant.get("runtime") or configured.get("runtime") or DEFAULT_RUNTIMES.get(name, "jvm")


def _baseline_name(run: dict[str, Any]) -> str | None:
    names = _variant_names(run)
    for name in names:
        configured = run.get("config", {}).get("variants", {}).get(name, {})
        if _variant(run, name).get("baseline") or configured.get("baseline"):
            return name
    return names[0] if names else None


def _metric(variant: dict[str, Any], key: str) -> Any:
    if key == "throughput":
        return variant.get("metrics", {}).get("requests", {}).get("throughput")
    if key == "errorRate":
        return variant.get("metrics", {}).get("requests", {}).get("errorRate")
    if key in ("p50", "p95", "p99", "p999"):
        return variant.get("metrics", {}).get("requests", {}).get("latency", {}).get(key)
    if key == "startup":
        return (variant.get("startup", {}).get("readyMs") or 0) / 1000.0 if variant.get("startup") else None
    if key == "peakMemory":
        return variant.get("resources", {}).get("peakMemoryBytes")
    return None


def _variant_card(run: dict[str, Any], name: str) -> str:
    variant = _variant(run, name)
    label = _variant_label(run, name)
    runtime = _variant_runtime(run, name)
    css = "variant-card native" if runtime == "native" else "variant-card"
    tag = "Native" if runtime == "native" else "JVM"
    if variant.get("status") != "ok":
        return f"""
<div class="card {css}">
  <span class="tag">{tag}</span>
  <h2>{_e(label)}</h2>
  <p class="sub">Variant did not complete: {_e(variant.get("error", "no result"))}</p>
</div>"""
    return f"""
<div class="card {css}">
  <span class="tag">{tag}</span>
  <h2>{_e(label)}</h2>
  <p class="sub">{_e(variant.get("image", ""))}</p>
  <div class="grid three" style="margin-top:1rem">
    <div class="metric"><span class="label">Throughput</span><span class="value">{_num(_metric(variant, "throughput"), 1)}</span><span class="note">requests/s</span></div>
    <div class="metric"><span class="label">p95 latency</span><span class="value">{_ms(_metric(variant, "p95"))}</span><span class="note">p99 {_ms(_metric(variant, "p99"))}</span></div>
    <div class="metric"><span class="label">Errors</span><span class="value">{_pct(_metric(variant, "errorRate"))}</span><span class="note">{_num(variant.get("metrics", {}).get("requests", {}).get("ko"), 0)} failed requests</span></div>
    <div class="metric"><span class="label">Startup</span><span class="value">{_seconds(_metric(variant, "startup"))}</span><span class="note">to first authenticated write</span></div>
    <div class="metric"><span class="label">Peak memory</span><span class="value">{_human_mib(_metric(variant, "peakMemory"))}</span><span class="note">idle {_human_mib(variant.get("resources", {}).get("idleMemoryBytes"))}</span></div>
    <div class="metric"><span class="label">Requests</span><span class="value">{_num(variant.get("metrics", {}).get("requests", {}).get("count"), 0)}</span><span class="note">{_num(variant.get("metrics", {}).get("measuredSeconds"), 1)} s measured</span></div>
  </div>
</div>"""


def _human_mib(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) / (1024 * 1024):,.1f} MiB"


def _format_metric(key: str, value: Any) -> str:
    if key == "throughput":
        return _num(value, 1)
    if key in ("p50", "p95", "p99"):
        return _ms(value)
    if key == "startup":
        return _seconds(value)
    if key == "peakMemory":
        return _human_mib(value)
    if key == "errorRate":
        return _pct(value)
    return _num(value, 1)


def _comparison_table(run: dict[str, Any]) -> str:
    names = _variant_names(run)
    if not names:
        return ""
    baseline = _baseline_name(run)
    others = [name for name in names if name != baseline]
    rows = [
        ("Throughput", "throughput", True),
        ("p95 latency", "p95", False),
        ("p99 latency", "p99", False),
        ("Startup", "startup", False),
        ("Peak memory", "peakMemory", False),
        ("Error rate", "errorRate", False),
    ]
    header = "<th>Metric</th>"
    if baseline:
        header += f"<th>{_e(_variant_label(run, baseline))}</th>"
    for name in others:
        header += f"<th>{_e(_variant_label(run, name))}</th><th>Δ vs baseline</th>"

    body = []
    for label, key, higher_is_better in rows:
        cells = [f'<td>{_e(label)}</td>']
        if baseline:
            baseline_value = _metric(_variant(run, baseline), key)
            cells.append(f'<td class="num">{_format_metric(key, baseline_value)}</td>')
            for name in others:
                value = _metric(_variant(run, name), key)
                cells.append(
                    f'<td class="num">{_format_metric(key, value)}</td>'
                    f'<td>{_delta(value, baseline_value, higher_is_better=higher_is_better)}</td>'
                )
        else:
            for name in names:
                cells.append(f'<td class="num">{_format_metric(key, _metric(_variant(run, name), key))}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")

    return f"""
<div class="section">
  <div class="section-head"><h2>Comparison</h2>
  <p>Deltas are relative to {_e(_variant_label(run, baseline)) if baseline else "the first variant"}.</p></div>
  <div class="table-wrap">
    <table>
      <thead><tr>{header}</tr></thead>
      <tbody>{"".join(body)}</tbody>
    </table>
  </div>
</div>"""


def _chart_cards() -> str:
    return """
<div class="grid two section">
  <div class="card chart-card"><h2>Throughput</h2><p class="sub">Higher is better.</p><div class="chart"><canvas id="throughput-chart"></canvas></div></div>
  <div class="card chart-card"><h2>Latency percentiles</h2><p class="sub">Lower is better.</p><div class="chart"><canvas id="latency-chart"></canvas></div></div>
  <div class="card chart-card"><h2>Startup</h2><p class="sub">Container start to the first authenticated write.</p><div class="chart"><canvas id="startup-chart"></canvas></div></div>
  <div class="card chart-card"><h2>Peak container memory</h2><p class="sub">cgroup peak over warm-up and measurement.</p><div class="chart"><canvas id="memory-chart"></canvas></div></div>
</div>"""


def _request_names(run: dict[str, Any]) -> list[str]:
    names: set[str] = set()
    for name in _variant_names(run):
        names.update(_variant(run, name).get("metrics", {}).get("byRequest", {}).keys())
    return sorted(names)


def _request_series(run: dict[str, Any], name: str) -> list[float]:
    by_request = _variant(run, name).get("metrics", {}).get("byRequest", {})
    return [float(by_request.get(request, {}).get("throughput") or 0.0) for request in _request_names(run)]


def _chart_data(run: dict[str, Any]) -> dict[str, Any]:
    names = _ok_variant_names(run)
    labels = [_variant_label(run, name) for name in names]
    data: dict[str, Any] = {
        "page": "run",
        "runId": run.get("runId"),
        "variants": names,
        "labels": labels,
        "palette": PALETTE[: len(names)],
        "throughput": [_metric(_variant(run, name), "throughput") or 0 for name in names],
        "latency": {
            "p50": [_metric(_variant(run, name), "p50") or 0 for name in names],
            "p95": [_metric(_variant(run, name), "p95") or 0 for name in names],
            "p99": [_metric(_variant(run, name), "p99") or 0 for name in names],
        },
        "startupSeconds": [_metric(_variant(run, name), "startup") or 0 for name in names],
        "peakMemoryMiB": [
            (_metric(_variant(run, name), "peakMemory") or 0) / (1024 * 1024) for name in names
        ],
    }
    request_names = _request_names(run)
    if request_names:
        data["requestNames"] = request_names
        data["requestThroughput"] = {
            name: _request_series(run, name) for name in names
        }
    timeline = {
        name: _variant(run, name).get("metrics", {}).get("timeline", [])
        for name in names
    }
    timeline = {name: rows for name, rows in timeline.items() if rows}
    if timeline:
        data["timeline"] = timeline
    return data


def _all_runs_table(runs: list[dict[str, Any]]) -> str:
    variant_names: list[str] = []
    labels: dict[str, str] = {}
    for run in runs:
        for name in _variant_names(run):
            if name not in labels:
                variant_names.append(name)
                labels[name] = _variant_label(run, name)

    rows = []
    for run in runs:
        slug = run.get("_slug", run.get("runId", ""))
        cells = []
        for name in variant_names:
            variant = _variant(run, name)
            if variant.get("status") == "ok":
                cells.append(
                    f'<td class="num">{_num(_metric(variant, "throughput"), 1)} req/s'
                    f'<br><span class="small muted">p95 {_ms(_metric(variant, "p95"))}'
                    f' · {_seconds(_metric(variant, "startup"))}</span></td>'
                )
            else:
                cells.append('<td class="num muted">n/a</td>')
        rows.append(
            "<tr>"
            f'<td><a href="runs/{_e(slug)}.html">{_e(run.get("runId", slug))}</a></td>'
            f'<td>{_e(_date(run.get("startedAt")))}</td>'
            f'<td>{_e(run.get("profile", ""))}</td>'
            f'<td>{_e(run.get("hardware", {}).get("cpu", {}).get("model", ""))}</td>'
            + "".join(cells)
            + f'<td>{_badge(run.get("valid"))}</td>'
            "</tr>"
        )

    header = "".join(f"<th>{_e(labels[name])}</th>" for name in variant_names)
    return f"""
<div class="table-wrap">
<table>
<thead><tr>
<th>Run</th><th>Date</th><th>Profile</th><th>CPU</th>
{header}<th>Status</th>
</tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
</div>"""


def _warnings(run: dict[str, Any]) -> str:
    warnings = run.get("warnings") or []
    if not warnings:
        return ""
    items = "".join(f"<li>{_e(item)}</li>" for item in warnings)
    return f'<div class="warning"><strong>Run warnings</strong><ul>{items}</ul></div>'


def _environment(run: dict[str, Any]) -> str:
    hardware = run.get("hardware", {})
    software = run.get("software", {})
    seed = run.get("seed", {})
    seeds = run.get("seeds", {})
    images = software.get("images", {})
    core_env = run.get("config", {}).get("core", {}).get("env", {})
    pool = f"{core_env.get('DB_POOL_MAX', 'n/a')} / {core_env.get('DB_POOL_MIN', 'n/a')}"
    image_lines = "".join(
        f"<dt>{_e(name)}</dt><dd><code>{_e(info.get('tag'))}</code>"
        f" <span class=\"muted small\">{_e((info.get('id') or '')[:19])}</span></dd>"
        for name, info in images.items()
    )

    seed_items: list[str] = []
    seen_seeds: set[str] = set()
    for name, item in seeds.items():
        key = item.get("key", name)
        if key in seen_seeds:
            continue
        seen_seeds.add(key)
        label = item.get("label") or _variant_label(run, name)
        attrs = ", ".join(item.get("attrs", [])) or "none"
        seed_items.append(
            f"<li><strong>{_e(label)}</strong>: {_num(item.get('seedUsers'))} users"
            f" · {_e(attrs)} · {_e(item.get('postgresVersion'))}"
            f" · dump {_e(human_bytes(item.get('dumpBytes')))}</li>"
        )
    if not seed_items and seed:
        seed_items.append(
            f"<li><strong>Dataset</strong>: {_num(seed.get('seedUsers'))} users"
            f" · {_e(', '.join(seed.get('attrs', [])) or 'none')}"
            f" · {_e(seed.get('postgresVersion'))}"
            f" · dump {_e(human_bytes(seed.get('dumpBytes')))}</li>"
        )
    return f"""
<div class="grid two section">
  <div class="card">
    <h2>Host</h2>
    <dl class="kv">
      <dt>CPU</dt><dd>{_e(hardware.get("cpu", {}).get("model"))}</dd>
      <dt>Logical CPUs</dt><dd>{_e(hardware.get("cpu", {}).get("logicalCpus"))}</dd>
      <dt>Memory</dt><dd>{_e(human_bytes(hardware.get("memoryBytes")))}</dd>
      <dt>OS</dt><dd>{_e(hardware.get("os", {}).get("name"))}</dd>
      <dt>Kernel</dt><dd>{_e(hardware.get("kernel"))}</dd>
      <dt>Docker</dt><dd>{_e(software.get("docker"))}</dd>
      <dt>Java</dt><dd><code>{_e((software.get("java") or "n/a").splitlines()[0] if software.get("java") else "n/a")}</code></dd>
    </dl>
  </div>
  <div class="card">
    <h2>Dataset and images</h2>
    <dl class="kv">
      <dt>Profile</dt><dd>{_e(run.get("profile"))}</dd>
      <dt>DB pool max/min</dt><dd>{_e(pool)}</dd>
      <dt>Datasets</dt><dd><ul class="small" style="margin:0;padding-left:1.1rem">{''.join(seed_items)}</ul></dd>
      {image_lines}
    </dl>
  </div>
</div>"""


def _request_table(run: dict[str, Any]) -> str:
    names = _request_names(run)
    variants = _ok_variant_names(run)
    if not names or not variants:
        return ""
    by_request = {
        name: _variant(run, name).get("metrics", {}).get("byRequest", {})
        for name in variants
    }
    rows = []
    for request in names:
        cells = [f"<td><code>{_e(request)}</code></td>"]
        for name in variants:
            item = by_request[name].get(request, {})
            cells.append(
                f'<td class="num">{_num(item.get("count"))}</td>'
                f'<td class="num">{_num(item.get("throughput"), 1)}</td>'
                f'<td class="num">{_ms(item.get("latency", {}).get("p95"))}</td>'
                f'<td class="num">{_ms(item.get("latency", {}).get("p99"))}</td>'
            )
        rows.append("<tr>" + "".join(cells) + "</tr>")

    header = "".join(
        f'<th colspan="4">{_e(_variant_label(run, name))}</th>' for name in variants
    )
    subheader = "".join("<th>Count</th><th>req/s</th><th>p95</th><th>p99</th>" for _ in variants)
    return f"""
<div class="section">
  <div class="section-head"><h2>Per-request breakdown</h2><p>Counts, throughput and latency by Gatling request.</p></div>
  <div class="table-wrap">
    <table>
      <thead>
        <tr><th rowspan="2">Request</th>{header}</tr>
        <tr>{subheader}</tr>
      </thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </div>
</div>"""


def _raw_links(run: dict[str, Any]) -> str:
    slug = _e(run.get("_slug", run.get("runId", "")))
    links = []
    for name in _ok_variant_names(run):
        label = _variant_label(run, name)
        prefix = f"{slug}/{name}"
        links.append(f'<a href="{prefix}/gatling/index.html">Gatling report ({_e(label)})</a>')
        links.append(f'<a href="{prefix}/metrics.json">metrics.json ({_e(label)})</a>')
        links.append(f'<a href="{prefix}/startup.json">startup.json ({_e(label)})</a>')
        links.append(f'<a href="{prefix}/resources.json">resources.json ({_e(label)})</a>')
        links.append(f'<a href="{prefix}/server-tail.log">server tail ({_e(label)})</a>')
    return f'<div class="raw-links">{"".join(links)}</div>'


def _render_run(run: dict[str, Any]) -> str:
    slug = run.get("_slug", run.get("runId", ""))
    body = f"""
<div class="hero">
  <div>
    <h1>{_e(run.get("runId", slug))}</h1>
    <p class="lead">{_e(run.get("profile", ""))} profile · {_e(_date(run.get("startedAt")))}<br>
    Syncope variants compared on PostgreSQL 19, each restored from its own version-appropriate dump.</p>
    <div class="meta">
      {_badge(run.get("valid"))}
      <span class="pill">{_e(run.get("hardware", {}).get("cpu", {}).get("model", ""))}</span>
      <span class="pill">{_e(human_bytes(run.get("hardware", {}).get("memoryBytes")))} RAM</span>
      <span class="pill">{_num(run.get("seed", {}).get("seedUsers"))} seeded users</span>
    </div>
  </div>
  <div class="card">
    <h2>Raw data</h2>
    <p class="sub">Every run keeps the normalized JSON and the original Gatling HTML report.</p>
    <div style="margin-top:.8rem">{_raw_links(run)}</div>
  </div>
</div>
{_warnings(run)}
<div class="grid auto">{''.join(_variant_card(run, name) for name in _variant_names(run))}</div>
{_comparison_table(run)}
{_chart_cards()}
<div class="grid two section">
  <div class="card chart-card"><h2>Throughput by request</h2><p class="sub">Which operation dominates.</p><div class="chart"><canvas id="requests-chart"></canvas></div></div>
  <div class="card chart-card"><h2>Throughput over time</h2><p class="sub">Requests per second, warm-up excluded.</p><div class="chart"><canvas id="timeline-chart"></canvas></div></div>
</div>
{_request_table(run)}
{_environment(run)}
"""
    return _page(
        title=f'{run.get("runId", slug)} · Syncope perf',
        body=body,
        base="../",
        description="Syncope variants benchmark run",
        chart_data=_chart_data(run),
    )


def _index(runs: list[dict[str, Any]], settings: Settings | None) -> str:
    if not runs:
        body = """
<div class="empty">
  <h1>No benchmark results yet</h1>
  <p class="muted">Run the harness on the target hardware, then commit the result directory.</p>
  <pre>make check
make seed
make bench
make site</pre>
  <p class="muted small">See <a href="methodology.html">methodology</a> for the measurement protocol.</p>
</div>"""
        return _page(
            title="Apache Syncope performance results",
            body=body,
            base="",
            description="No results yet",
        )

    latest = runs[0]
    title = (settings.site.get("title") if settings else None) or "Apache Syncope: JVM vs Native"
    description = (
        settings.site.get("description") if settings else None
    ) or "Reproducible performance comparison of Syncope variants."
    latest_labels = [_variant_label(latest, name) for name in _variant_names(latest)]
    page_title = title
    if latest_labels:
        page_title = "Apache Syncope: " + " vs ".join(
            label.removeprefix("Syncope ") for label in latest_labels
        )
    body = f"""
<div class="hero">
  <div>
    <h1>{_e(page_title)}</h1>
    <p class="lead">{_e(description)} Each Syncope version gets its own fresh PostgreSQL 19
    container and version-appropriate dump, with the same resource limits and the same Gatling
    workload.</p>
    <div class="meta">
      <span class="pill good">latest: {_e(_date(latest.get("startedAt")))}</span>
      <span class="pill">{_e(latest.get("profile"))} profile</span>
      <span class="pill">{_e(" · ".join(_variant_label(latest, name) for name in _variant_names(latest)))}</span>
      <span class="pill">{_e(latest.get("hardware", {}).get("cpu", {}).get("model", ""))}</span>
      <span class="pill">{_num(latest.get("seed", {}).get("seedUsers"))} seeded users</span>
      {_badge(latest.get("valid"))}
    </div>
  </div>
  <div class="card">
    <h2>How to read this</h2>
    <p class="sub">Throughput and latency come from the measured Gatling window; startup is the time
    to the first authenticated write; memory is the container cgroup peak.</p>
    <p class="sub" style="margin-top:.7rem">Deltas are relative to the configured baseline
    (Syncope 5.0 JVM). Positive throughput is good; negative latency, startup and memory are good.</p>
    <p class="sub" style="margin-top:.7rem"><a href="methodology.html">Read the methodology →</a></p>
  </div>
</div>
{_warnings(latest)}
<div class="grid auto">{''.join(_variant_card(latest, name) for name in _variant_names(latest))}</div>
{_comparison_table(latest)}
{_chart_cards()}
<div class="grid two section">
  <div class="card chart-card"><h2>Throughput by request</h2><p class="sub">Latest run.</p><div class="chart"><canvas id="requests-chart"></canvas></div></div>
  <div class="card chart-card"><h2>Throughput over time</h2><p class="sub">Latest run, warm-up excluded.</p><div class="chart"><canvas id="timeline-chart"></canvas></div></div>
</div>
<div class="section">
  <div class="section-head"><h2>All runs</h2><p>{len(runs)} result director{'y' if len(runs) == 1 else 'ies'}.</p></div>
  {_all_runs_table(runs)}
</div>
"""
    return _page(
        title=page_title,
        body=body,
        base="",
        description=description,
        chart_data=_chart_data(latest),
    )


def _methodology(settings: Settings | None) -> str:
    title = (settings.site.get("title") if settings else None) or "Apache Syncope: JVM vs Native"
    body = f"""
<div class="hero">
  <div>
    <h1>Methodology</h1>
    <p class="lead">What is measured, how the variants are isolated, and what can make a result
    misleading.</p>
  </div>
</div>
<div class="grid two">
  <div class="card">
    <h2>Workload</h2>
    <p class="sub">Gatling (Java DSL) drives the Syncope REST API with Basic authentication:</p>
    <ul class="small">
      <li><strong>read</strong> — <code>GET /users/{{username}}?details=false</code></li>
      <li><strong>search</strong> — <code>GET /users?realm=/&amp;fiql=username==...&amp;details=false</code></li>
      <li><strong>crud</strong> — create, read, update and delete a temporary user</li>
      <li><strong>login</strong> — <code>POST /accessTokens/login</code></li>
    </ul>
    <p class="sub">The default mix is 35% read, 25% search, 30% CRUD and 10% login, with a think
    time between requests. The exact values are in <code>config/benchmark.json</code>.</p>
  </div>
  <div class="card">
    <h2>Readiness and startup</h2>
    <p class="sub">The Docker images do not expose <code>/actuator/health</code>, and
    <code>/users/self</code> can answer before the content loader is finished. The harness waits
    for an authenticated <strong>create + delete</strong> probe to succeed. Startup is measured
    from the container's <code>StartedAt</code> timestamp to that moment.</p>
  </div>
  <div class="card">
    <h2>Dataset</h2>
    <p class="sub">The seeder creates <code>perf000000</code> … <code>perfNNNNNN</code> with
    <code>email</code> plus any additional mandatory user attributes required by the image (it
    discovers them while probing user creation). It verifies the count, runs
    <code>VACUUM (ANALYZE)</code> and dumps the database with <code>pg_dump -Fc</code>. Each
    Syncope version gets its own dump and a fresh PostgreSQL 19 container; variants sharing a
    version (for example 5.0 JVM and 5.0 Native) restore the same dump. The data size and shape
    are the same, but 4.1/4.2 (OpenJPA) and 5.0 (Hibernate) use different schemas.</p>
  </div>
  <div class="card">
    <h2>Resource isolation</h2>
    <p class="sub">All Core containers get the same <code>--cpus</code>, <code>--memory</code>
    and <code>--memory-swap</code>. JVM variants run with a fixed 2 GiB heap; Native Image has no
    heap. PostgreSQL gets its own container and limits, identical for all variants. Runs are
    sequential, so two Core instances never compete for CPU.</p>
  </div>
  <div class="card">
    <h2>Measurement window</h2>
    <p class="sub">Each variant runs the same simulation twice: a discarded warm-up and a measured
    window. The measured window's binary Gatling log is parsed directly; percentiles, throughput
    and the per-second timeline are computed by the harness. Raw HTML reports are kept for
    inspection.</p>
  </div>
  <div class="card">
    <h2>Fairness caveats</h2>
    <ul class="small">
      <li>Within a Syncope version, the images must come from the same source and configuration;
      the database content comes from that version's JVM seed image. Across versions, 4.1/4.2 and
      5.0 use different persistence stacks and schemas, so the comparison is not purely a runtime
      comparison.</li>
      <li>Gatling runs on the same host. On a small machine it can become the bottleneck; the
      recorded hardware and request rate make this visible.</li>
      <li>Audit is enabled and scheduled cleanup jobs run, as in a default deployment.</li>
      <li>Order effects (thermal, cache, background vacuum) are real. Use
      <code>--order syncope415,syncope42,jvm,native</code> or <code>--repeat</code> to check
      them.</li>
      <li>Latency is measured by Gatling on the host; it includes the network stack and the
      client, not only Core.</li>
    </ul>
  </div>
</div>
<div class="section">
  <div class="card">
    <h2>Reproduce</h2>
    <pre class="small">make check
make seed
make bench
make site</pre>
    <p class="sub">Results are stored under <code>results/&lt;run-id&gt;/</code>. Commit that
    directory to publish it with the GitHub Pages workflow.</p>
  </div>
</div>
"""
    return _page(
        title=f"Methodology · {title}",
        body=body,
        base="",
        description="Measurement methodology and fairness caveats",
    )


def _copy_assets(out_dir: Path) -> None:
    source = PROJECT_ROOT / "site" / "assets"
    destination = ensure_dir(out_dir / "assets")
    for item in source.iterdir():
        if item.is_file():
            shutil.copy2(item, destination / item.name)


def _copy_run_artifacts(run: dict[str, Any], out_dir: Path) -> None:
    slug = run.get("_slug", run.get("runId", ""))
    source_dir = Path(run.get("_path", ""))
    if not source_dir.is_dir():
        return
    for variant in _variant_names(run):
        variant_dir = source_dir / variant
        if not variant_dir.is_dir():
            continue
        target = ensure_dir(out_dir / "runs" / slug / variant)
        report = variant_dir / "gatling"
        if report.is_dir():
            shutil.rmtree(target / "gatling", ignore_errors=True)
            shutil.copytree(report, target / "gatling")
        for name in ("metrics.json", "startup.json", "resources.json", "summary.json", "server-tail.log"):
            source = variant_dir / name
            if source.is_file():
                shutil.copy2(source, target / name)


def build_site(
    results_dir: Path,
    out_dir: Path,
    *,
    settings: Settings | None = None,
    description: str | None = None,
) -> Path:
    ensure_dir(out_dir)
    _copy_assets(out_dir)
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    runs: list[dict[str, Any]] = []
    if results_dir.is_dir():
        for run_json in results_dir.glob("*/run.json"):
            data = read_json(run_json)
            if isinstance(data, dict):
                data["_slug"] = run_json.parent.name
                data["_path"] = str(run_json.parent)
                runs.append(data)
    runs.sort(key=lambda item: str(item.get("startedAt", "")), reverse=True)

    for run in runs:
        _copy_run_artifacts(run, out_dir)

    ensure_dir(out_dir / "runs")
    (out_dir / "index.html").write_text(_index(runs, settings), encoding="utf-8")
    (out_dir / "methodology.html").write_text(_methodology(settings), encoding="utf-8")
    for run in runs:
        slug = run.get("_slug", run.get("runId", ""))
        (out_dir / "runs" / f"{slug}.html").write_text(_render_run(run), encoding="utf-8")

    write_json(
        out_dir / "results.json",
        {
            "schemaVersion": 1,
            "generatedAt": iso(),
            "runs": [
                {
                    key: value
                    for key, value in run.items()
                    if not key.startswith("_")
                }
                for run in runs
            ],
        },
    )
    return out_dir

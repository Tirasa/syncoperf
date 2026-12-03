/* SPDX-License-Identifier: Apache-2.0 */
(function () {
  "use strict";

  const data = window.SYNCOPERF || {};
  if (typeof Chart === "undefined") {
    return;
  }

  const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const ink = dark ? "#e8edf3" : "#17212b";
  const muted = dark ? "#9dacbb" : "#5f6f80";
  const grid = dark ? "rgba(157,172,187,.16)" : "rgba(95,111,128,.16)";
  const p50 = dark ? "#8ea7ff" : "#4f7ee8";
  const p95 = dark ? "#ffc46b" : "#d98a00";
  const p99 = dark ? "#ff8a80" : "#c43b32";
  const fallbackPalette = [dark ? "#7fa2ff" : "#2457d6", dark ? "#46d3a4" : "#0b8f6a", "#b26a00", "#7b4fbf"];
  const palette = (data.palette && data.palette.length) ? data.palette : fallbackPalette;

  Chart.defaults.color = muted;
  Chart.defaults.borderColor = grid;
  Chart.defaults.font.family =
    'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
  Chart.defaults.font.size = 12;

  function baseOptions(yTitle, horizontal) {
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      indexAxis: horizontal ? "y" : "x",
      plugins: {
        legend: {
          labels: { color: ink, boxWidth: 12, boxHeight: 12, usePointStyle: true },
        },
        tooltip: {
          callbacks: {
            label: function (ctx) {
              const value = ctx.parsed[horizontal ? "x" : "y"];
              const suffix = ctx.dataset.suffix || "";
              return ctx.dataset.label + ": " + Number(value).toLocaleString() + suffix;
            },
          },
        },
      },
      scales: {
        x: {
          ticks: { color: muted, maxRotation: horizontal ? 0 : 35 },
          grid: { color: grid },
          title: { display: !!yTitle && horizontal, text: yTitle, color: muted },
        },
        y: {
          beginAtZero: true,
          ticks: { color: muted },
          grid: { color: grid },
          title: { display: !!yTitle && !horizontal, text: yTitle, color: muted },
        },
      },
    };
  }

  function make(id, config) {
    const canvas = document.getElementById(id);
    if (!canvas) {
      return;
    }
    new Chart(canvas.getContext("2d"), config);
  }

  function bar(id, labels, datasets, yTitle, horizontal) {
    make(id, {
      type: "bar",
      data: { labels: labels, datasets: datasets },
      options: baseOptions(yTitle, horizontal),
    });
  }

  function line(id, labels, datasets, yTitle) {
    make(id, {
      type: "line",
      data: { labels: labels, datasets: datasets },
      options: baseOptions(yTitle, false),
    });
  }

  const variants = Array.isArray(data.variants) ? data.variants : [];
  const labels = Array.isArray(data.labels) ? data.labels : [];
  const labelFor = function (name) {
    const index = variants.indexOf(name);
    return index >= 0 && labels[index] ? labels[index] : name;
  };
  const colorFor = function (name) {
    const index = variants.indexOf(name);
    return palette[(index >= 0 ? index : 0) % palette.length];
  };

  if (labels.length) {
    if (Array.isArray(data.throughput)) {
      bar(
        "throughput-chart",
        labels,
        [
          {
            label: "Requests/s",
            data: data.throughput,
            backgroundColor: palette,
            borderRadius: 8,
            maxBarThickness: 90,
            suffix: " req/s",
          },
        ],
        "Requests per second"
      );
    }

    if (data.latency) {
      bar(
        "latency-chart",
        labels,
        [
          { label: "p50", data: data.latency.p50, backgroundColor: p50, borderRadius: 6 },
          { label: "p95", data: data.latency.p95, backgroundColor: p95, borderRadius: 6 },
          { label: "p99", data: data.latency.p99, backgroundColor: p99, borderRadius: 6 },
        ],
        "Milliseconds"
      );
    }

    if (Array.isArray(data.startupSeconds)) {
      bar(
        "startup-chart",
        labels,
        [
          {
            label: "Startup",
            data: data.startupSeconds,
            backgroundColor: palette,
            borderRadius: 8,
            maxBarThickness: 90,
            suffix: " s",
          },
        ],
        "Seconds"
      );
    }

    if (Array.isArray(data.peakMemoryMiB)) {
      bar(
        "memory-chart",
        labels,
        [
          {
            label: "Peak container memory",
            data: data.peakMemoryMiB,
            backgroundColor: palette,
            borderRadius: 8,
            maxBarThickness: 90,
            suffix: " MiB",
          },
        ],
        "MiB"
      );
    }
  }

  if (Array.isArray(data.requestNames) && data.requestNames.length && data.requestThroughput) {
    const datasets = variants
      .filter(function (name) { return Array.isArray(data.requestThroughput[name]); })
      .map(function (name) {
        return {
          label: labelFor(name),
          data: data.requestThroughput[name],
          backgroundColor: colorFor(name),
          borderRadius: 5,
          suffix: " req/s",
        };
      });
    bar("requests-chart", data.requestNames, datasets, "Requests per second", true);
  }

  if (data.timeline) {
    const first = variants.find(function (name) {
      return Array.isArray(data.timeline[name]) && data.timeline[name].length;
    });
    if (first) {
      const seconds = data.timeline[first].map(function (row) { return row.second; });
      const total = function (rows) {
        return rows.map(function (row) { return row.ok + row.ko; });
      };
      const datasets = variants
        .filter(function (name) { return Array.isArray(data.timeline[name]); })
        .map(function (name) {
          return {
            label: labelFor(name),
            data: total(data.timeline[name]),
            borderColor: colorFor(name),
            backgroundColor: colorFor(name),
            pointRadius: 0,
            borderWidth: 2,
            tension: 0.25,
          };
        });
      line("timeline-chart", seconds, datasets, "Requests per second");
    }
  }
})();

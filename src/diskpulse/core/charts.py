"""Deterministic high-DPI print charts rendered without a display server."""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .models import BenchmarkResult

PALETTE = {"read": "#1676b8", "write": "#e67e22", "latency": "#6c5b9e", "grid": "#d8dee5"}


def _finish(fig: plt.Figure, path: Path) -> str:
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return str(path)


def performance_chart(results: list[BenchmarkResult], path: Path) -> str:
    selected = [item for item in results if item.phase.preset != "Auto Multi-Block Sweep"][:12]
    if not selected:
        selected = results[:12]
    labels = [item.phase.name.replace("_", "\n") for item in selected]
    values = [item.mb_s for item in selected]
    colors = [PALETTE["read"] if "read" in item.phase.rw and "write" not in item.phase.rw else PALETTE["write"]
              for item in selected]
    fig, axis = plt.subplots(figsize=(8.2, 3.8))
    axis.bar(np.arange(len(values)), values, color=colors)
    axis.set_ylabel("Throughput (MB/s)")
    axis.set_title("Sequential and random workload performance")
    axis.set_xticks(np.arange(len(labels)), labels, fontsize=7)
    axis.grid(axis="y", color=PALETTE["grid"], linewidth=0.6)
    axis.set_axisbelow(True)
    fig.tight_layout()
    return _finish(fig, path)


def sweep_chart(results: list[BenchmarkResult], path: Path) -> str:
    sweep = [item for item in results if item.phase.preset == "Auto Multi-Block Sweep"]
    order = {"4K": 4, "64K": 64, "256K": 256, "1024K": 1024, "4096K": 4096}
    fig, axis = plt.subplots(figsize=(8.2, 3.8))
    for mode, label, color in (("read", "Sequential read", PALETTE["read"]),
                               ("write", "Sequential write", PALETTE["write"]),
                               ("randread", "Random read", "#299a72"),
                               ("randwrite", "Random write", "#b34848")):
        rows = sorted((item for item in sweep if item.phase.rw == mode), key=lambda item: order.get(item.phase.bs, 0))
        if rows:
            axis.plot([order.get(item.phase.bs, 0) for item in rows], [item.mb_s for item in rows],
                      marker="o", linewidth=1.8, label=label, color=color)
    axis.set_xscale("log", base=2)
    axis.set_xticks(list(order.values()), list(order.keys()))
    axis.set_xlabel("Block size")
    axis.set_ylabel("Throughput (MB/s)")
    axis.set_title("Block-size scaling sweep")
    axis.grid(color=PALETTE["grid"], linewidth=0.6)
    if sweep:
        axis.legend(fontsize=8, ncol=2)
    else:
        axis.text(0.5, 0.5, "Multi-block sweep not run", transform=axis.transAxes,
                  ha="center", va="center", color="#5d6874")
    fig.tight_layout()
    return _finish(fig, path)


def latency_chart(results: list[BenchmarkResult], path: Path) -> str:
    selected = results[:10]
    labels = [item.phase.name.replace("_", "\n") for item in selected]
    x = np.arange(len(selected))
    width = 0.2
    fig, axis = plt.subplots(figsize=(8.2, 3.8))
    for index, (name, color) in enumerate((("clat_p50_ns", "#78a6c8"), ("clat_p95_ns", "#467fae"),
                                          ("clat_p99_ns", "#6c5b9e"), ("clat_p999_ns", "#b34848"))):
        values = [getattr(item, name) / 1_000_000 for item in selected]
        axis.bar(x + (index - 1.5) * width, values, width, label=name.replace("clat_", "").replace("_ns", ""),
                 color=color)
    axis.set_ylabel("Completion latency (ms)")
    axis.set_title("Latency distribution")
    axis.set_xticks(x, labels, fontsize=7)
    axis.grid(axis="y", color=PALETTE["grid"], linewidth=0.6)
    axis.set_axisbelow(True)
    axis.legend(fontsize=8, ncol=4)
    fig.tight_layout()
    return _finish(fig, path)


def generate_charts(results: list[BenchmarkResult], directory: str | Path) -> dict[str, str]:
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    return {
        "performance": performance_chart(results, target / "performance.png"),
        "sweep": sweep_chart(results, target / "sweep.png"),
        "latency": latency_chart(results, target / "latency.png"),
    }

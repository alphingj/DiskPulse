"""Typical benchmark baselines for common drive models."""
from __future__ import annotations

from typing import Any

MODEL_BASELINES: dict[str, dict[str, float]] = {
    "Samsung SSD 980 PRO 1TB": {
        "sequential_read": 7000.0,
        "sequential_write": 5000.0,
        "random_read": 4000.0,
        "random_write": 3500.0,
    },
    "Portable USB HDD": {
        "sequential_read": 120.0,
        "sequential_write": 110.0,
        "random_read": 1.5,
        "random_write": 1.5,
    },
    "TOSHIBA HDWU120": {
        "sequential_read": 250.0,
        "sequential_write": 240.0,
        "random_read": 2.0,
        "random_write": 2.0,
    },
    "TOSHIBA MG03SCA100": {
        "sequential_read": 160.0,
        "sequential_write": 155.0,
        "random_read": 1.5,
        "random_write": 1.5,
    },
    "generic": {
        "sequential_read": 200.0,
        "sequential_write": 180.0,
        "random_read": 5.0,
        "random_write": 5.0,
    },
}


def _baseline_for(model: str) -> tuple[str, dict[str, float]]:
    text = (model or "").strip()
    if text in MODEL_BASELINES:
        return text, MODEL_BASELINES[text]
    lowered = text.lower()
    for name, values in MODEL_BASELINES.items():
        if name == "generic":
            continue
        if lowered and (lowered in name.lower() or name.lower() in lowered):
            return name, values
    return "generic", MODEL_BASELINES["generic"]


def _result_metrics(result: Any) -> tuple[str, float]:
    if isinstance(result, dict):
        phase = result.get("phase") or {}
        name = str(phase.get("name", "") if isinstance(phase, dict) else phase)
        if "mb_s" in result and result["mb_s"] is not None:
            speed = float(result["mb_s"])
        else:
            speed = float(result.get("bw_bytes", 0.0)) / 1_000_000
        return name, speed
    phase = getattr(result, "phase", None)
    name = str(getattr(phase, "name", ""))
    speed = float(getattr(result, "mb_s", 0.0))
    return name, speed


def compare_to_baseline(model: str, results: list[Any]) -> dict[str, Any]:
    """Compare measured throughput with the typical baseline for a model."""
    baseline_name, baseline = _baseline_for(model)
    deltas: list[float] = []
    workloads: dict[str, dict[str, float]] = {}
    for result in results or []:
        name, speed = _result_metrics(result)
        expected = baseline.get(name)
        if not expected:
            continue
        delta = (speed - expected) / expected * 100.0
        deltas.append(delta)
        workloads[name] = {
            "measured_mb_s": round(speed, 2),
            "baseline_mb_s": expected,
            "percent_delta": round(delta, 1),
        }
    if not deltas:
        return {
            "status": "normal",
            "percent_delta": 0.0,
            "note": "No comparable benchmark workloads were found.",
            "model": model,
            "baseline_model": baseline_name,
            "workloads": workloads,
        }
    percent_delta = round(sum(deltas) / len(deltas), 1)
    if percent_delta <= -20.0:
        status = "below"
        note = f"{abs(percent_delta):.0f}% below normal for {baseline_name}"
    elif percent_delta >= 20.0:
        status = "above"
        note = f"{percent_delta:.0f}% above normal for {baseline_name}"
    else:
        status = "normal"
        note = f"Within normal range for {baseline_name} ({percent_delta:+.0f}%)"
    return {
        "status": status,
        "percent_delta": percent_delta,
        "note": note,
        "model": model,
        "baseline_model": baseline_name,
        "workloads": workloads,
    }

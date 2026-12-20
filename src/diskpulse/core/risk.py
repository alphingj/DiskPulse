"""Failure-rate-based risk rating and plain-language verdicts."""
from __future__ import annotations

from typing import Any

from .models import SmartReport

# Weights loosely based on published fleet failure-rate data (e.g. Backblaze).
FAILURE_WEIGHTS: dict[int, float] = {
    5: 5.0,    # Reallocated_Sector_Ct
    187: 5.0,  # Reported_Uncorrect
    188: 1.0,  # Command_Timeout
    197: 10.0,  # Current_Pending_Sector
    198: 10.0,  # Offline_Uncorrectable
}


def _attribute_map(report: SmartReport) -> dict[int, Any]:
    return {item.id: item for item in report.attributes}


def risk_score(report: SmartReport) -> float:
    attrs = _attribute_map(report)
    score = 0.0
    for attr_id, weight in FAILURE_WEIGHTS.items():
        attr = attrs.get(attr_id)
        if attr is not None and attr.raw_int > 0:
            score += weight * attr.raw_int
    return score


def risk_rating(report: SmartReport) -> str:
    """Return one of: healthy, monitor, elevated risk, critical."""
    if report.health_passed is False:
        return "critical"
    nvme = report.nvme or {}
    try:
        media_errors = int(nvme.get("media_errors", 0) or 0)
    except (TypeError, ValueError):
        media_errors = 0
    if media_errors > 0:
        return "critical"
    score = risk_score(report)
    if score >= 50:
        return "critical"
    if score >= 10:
        return "elevated risk"
    if score > 0:
        return "monitor"
    return "healthy"


def plain_verdict(report: SmartReport,
                  trend: dict[int, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Build a short sentence, reason, action and recheck interval for a drive."""
    rating = risk_rating(report)
    attrs = _attribute_map(report)
    reasons: list[str] = []
    if report.health_passed is False:
        reasons.append("the drive reports a SMART failure")
    for attr_id in (197, 198, 5, 187, 188):
        attr = attrs.get(attr_id)
        if attr is not None and attr.raw_int > 0:
            reasons.append(f"{attr.name.replace('_', ' ')} is {attr.raw_int}")
    if trend:
        for attr_id, info in trend.items():
            if isinstance(info, dict) and info.get("delta", 0) > 0:
                name = info.get("name", f"attribute {attr_id}")
                reasons.append(f"{name} increased by {info['delta']}")
    reason = "; ".join(reasons) if reasons else "No failure indicators were found in the SMART data."
    if rating == "critical":
        sentence = "Stop using this drive for important data; back up now and replace it."
        action = "Back up immediately and replace the drive."
        recheck_days = 1
    elif rating == "elevated risk":
        sentence = "Usable for non-critical data; back up now; recheck in 7 days."
        action = "Back up important data now and replace the drive if counts increase."
        recheck_days = 7
    elif rating == "monitor":
        sentence = "Drive is usable; monitor it and recheck in 14 days."
        action = "Keep backups current and watch for increasing error counts."
        recheck_days = 14
    else:
        sentence = "Drive looks healthy; keep backups and recheck in 30 days."
        action = "Keep regular backups and recheck periodically."
        recheck_days = 30
    return {
        "sentence": sentence,
        "reason": reason,
        "action": action,
        "recheck_days": recheck_days,
        "rating": rating,
    }

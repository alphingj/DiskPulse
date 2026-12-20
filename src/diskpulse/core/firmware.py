"""Known-bad drive firmware checks."""
from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any

KNOWN_BAD_FIRMWARE: list[dict[str, str]] = [
    {
        "model_pattern": "*840 evo*",
        "firmware_pattern": "ext0*",
        "reason": "Early Samsung 840 EVO firmware suffers from read-speed degradation on old data.",
        "recommendation": "Update firmware to EXT0BB6Q or later using Samsung Magician.",
    },
    {
        "model_pattern": "*870 evo*",
        "firmware_pattern": "svt01*",
        "reason": "Early Samsung 870 EVO firmware has known reliability issues.",
        "recommendation": "Update to the latest Samsung firmware (SVT02B6Q or newer).",
    },
    {
        "model_pattern": "*st3000dm001*",
        "firmware_pattern": "cc*",
        "reason": "Seagate ST3000DM001 drives have a high historical failure rate and early firmware issues.",
        "recommendation": "Keep verified backups and check for a newer Seagate firmware release.",
    },
    {
        "model_pattern": "*ssdsa2*",
        "firmware_pattern": "4pc103*",
        "reason": "Early Intel SSD 320 firmware can drop to 8 MB capacity after a power loss.",
        "recommendation": "Update firmware to 4PC10362 or later.",
    },
]


def check_firmware(model: str, firmware: str) -> dict[str, Any]:
    """Compare a model and firmware string against the known-bad list."""
    model_text = (model or "").strip().lower()
    firmware_text = (firmware or "").strip().lower()
    for entry in KNOWN_BAD_FIRMWARE:
        if (
            fnmatchcase(model_text, entry["model_pattern"].lower())
            and fnmatchcase(firmware_text, entry["firmware_pattern"].lower())
        ):
            return {
                "warning": True,
                "reason": entry["reason"],
                "recommendation": entry["recommendation"],
                "matched_model": entry["model_pattern"],
                "matched_firmware": entry["firmware_pattern"],
            }
    return {
        "warning": False,
        "reason": "No known firmware issues found for this model.",
        "recommendation": "Keep firmware up to date and check the vendor support page.",
    }

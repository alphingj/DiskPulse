"""Plain-language glossary for common SMART attributes."""
from __future__ import annotations

from typing import Any

ATTRIBUTE_GLOSSARY: dict[int, dict[str, str]] = {
    1: {
        "name": "Raw_Read_Error_Rate",
        "meaning": "Rate of uncorrected read errors encountered by the drive.",
        "why": "Rising read errors can indicate media damage or a failing head.",
        "bad_value": "A growing raw count or a normalized value near the threshold.",
    },
    3: {
        "name": "Spin_Up_Time",
        "meaning": "Average time the drive takes to spin up to operating speed.",
        "why": "Slow spin-up can point to a weak motor or power supply.",
        "bad_value": "A sudden increase compared with earlier scans.",
    },
    4: {
        "name": "Start_Stop_Count",
        "meaning": "Number of times the drive spindle has started and stopped.",
        "why": "Very high counts indicate heavy power cycling.",
        "bad_value": "Hundreds of thousands of cycles on a desktop drive.",
    },
    5: {
        "name": "Reallocated_Sector_Ct",
        "meaning": "Sectors that were remapped to the drive's spare area.",
        "why": "Growing reallocations are one of the strongest failure predictors.",
        "bad_value": "Any increase over time, especially more than a few sectors.",
    },
    7: {
        "name": "Seek_Error_Rate",
        "meaning": "Rate of seek errors while positioning the read/write head.",
        "why": "Rising seek errors can indicate mechanical wear or head issues.",
        "bad_value": "A growing raw count or a normalized value near the threshold.",
    },
    9: {
        "name": "Power_On_Hours",
        "meaning": "Total number of hours the drive has been powered on.",
        "why": "Shows drive age and helps compare wear against expected life.",
        "bad_value": "Not a failure by itself; very high values mean an older drive.",
    },
    10: {
        "name": "Spin_Retry_Count",
        "meaning": "Number of times the drive had to retry spinning up.",
        "why": "Spin retries suggest motor or power problems.",
        "bad_value": "Any value above zero.",
    },
    12: {
        "name": "Power_Cycle_Count",
        "meaning": "Number of full power-on and power-off cycles.",
        "why": "Helps track age and power-loss history.",
        "bad_value": "Not a failure by itself; rapid growth may indicate unstable power.",
    },
    22: {
        "name": "Helium_Level",
        "meaning": "Helium fill level in sealed enterprise hard drives.",
        "why": "A drop can indicate a seal leak and reduced cooling or reliability.",
        "bad_value": "Below 90% or a falling trend.",
    },
    174: {
        "name": "Unsafe_Shutdown_Count",
        "meaning": "Power losses that did not follow a clean shutdown.",
        "why": "Frequent unsafe shutdowns can stress the drive and point at PSU or cable issues.",
        "bad_value": "A rising count over time.",
    },
    177: {
        "name": "Wear_Leveling_Count",
        "meaning": "SSD wear-leveling indicator; lower normalized values mean more wear.",
        "why": "Tracks flash endurance consumption.",
        "bad_value": "A normalized value approaching the threshold.",
    },
    184: {
        "name": "End-to-End_Error",
        "meaning": "Errors detected by end-to-end data integrity checks.",
        "why": "Indicates data corruption inside the drive's data path.",
        "bad_value": "Any value above zero.",
    },
    187: {
        "name": "Reported_Uncorrect",
        "meaning": "Uncorrectable errors reported to the host.",
        "why": "Strongly associated with imminent drive failure.",
        "bad_value": "Any value above zero.",
    },
    188: {
        "name": "Command_Timeout",
        "meaning": "Commands that timed out before completing.",
        "why": "Often caused by cable, port or power problems, but can also indicate drive trouble.",
        "bad_value": "A growing count over time.",
    },
    190: {
        "name": "Airflow_Temperature_Cel",
        "meaning": "Drive temperature measured near the airflow path.",
        "why": "High temperatures accelerate wear and can cause throttling.",
        "bad_value": "Sustained values above 50-60°C.",
    },
    191: {
        "name": "G-Sense_Error_Rate",
        "meaning": "Shock and vibration events detected by the drive's accelerometer.",
        "why": "Physical impacts can damage heads and media.",
        "bad_value": "A high or rapidly growing count.",
    },
    192: {
        "name": "Power-Off_Retract_Count",
        "meaning": "Times the heads were retracted on power-off.",
        "why": "Unexpected retracts can indicate power loss or cable issues.",
        "bad_value": "A rapidly growing count.",
    },
    193: {
        "name": "Load_Cycle_Count",
        "meaning": "Number of head load and unload cycles.",
        "why": "Laptop drives have a limited load-cycle rating.",
        "bad_value": "Approaching or exceeding the drive's rated cycle count.",
    },
    194: {
        "name": "Temperature_Celsius",
        "meaning": "Current drive temperature in degrees Celsius.",
        "why": "Heat is a major contributor to drive wear and failure.",
        "bad_value": "Sustained values above 50-60°C.",
    },
    196: {
        "name": "Reallocated_Event_Count",
        "meaning": "Number of reallocation events for bad sectors.",
        "why": "Shows how often the drive has had to remap sectors.",
        "bad_value": "Any increase over time.",
    },
    197: {
        "name": "Current_Pending_Sector",
        "meaning": "Sectors waiting to be reallocated because they could not be read reliably.",
        "why": "Pending sectors can cause data loss and often precede failure.",
        "bad_value": "Any value above zero.",
    },
    198: {
        "name": "Offline_Uncorrectable",
        "meaning": "Sectors that could not be corrected during offline scans.",
        "why": "Indicates unrecoverable media errors.",
        "bad_value": "Any value above zero.",
    },
    199: {
        "name": "UDMA_CRC_Error_Count",
        "meaning": "CRC errors on the interface between the drive and host.",
        "why": "Usually points to a bad cable, port or USB enclosure rather than the disk itself.",
        "bad_value": "A growing count over time.",
    },
    233: {
        "name": "Media_Wearout_Indicator",
        "meaning": "SSD flash wear indicator; lower normalized values mean more wear.",
        "why": "Tracks remaining flash endurance.",
        "bad_value": "A normalized value approaching the threshold.",
    },
    241: {
        "name": "Total_LBAs_Written",
        "meaning": "Total logical blocks written to the drive.",
        "why": "Used to estimate SSD endurance consumption and write workload.",
        "bad_value": "Not a failure by itself; compare with rated endurance.",
    },
    242: {
        "name": "Total_LBAs_Read",
        "meaning": "Total logical blocks read from the drive.",
        "why": "Shows read workload and helps interpret wear.",
        "bad_value": "Not a failure by itself.",
    },
}


ATTRIBUTE_CLASS: dict[int, str] = {
    5: "pre-fail", 187: "pre-fail", 188: "pre-fail", 197: "pre-fail",
    198: "pre-fail", 199: "pre-fail", 196: "pre-fail",
    9: "old-age", 12: "old-age", 193: "old-age", 174: "old-age",
    191: "old-age", 192: "old-age",
    194: "informational", 190: "informational", 22: "informational",
    177: "wear", 233: "wear", 241: "wear", 242: "wear",
}


def glossary_for(attr_id: int) -> dict[str, Any]:
    """Return a copy of the glossary entry for an attribute id."""
    entry = ATTRIBUTE_GLOSSARY.get(attr_id)
    if entry is not None:
        result = dict(entry)
        result["class"] = ATTRIBUTE_CLASS.get(attr_id, "informational")
        return result
    return {
        "name": f"Attribute {attr_id}",
        "meaning": "No glossary entry is available for this attribute.",
        "why": "Unknown attributes may be vendor-specific.",
        "bad_value": "Varies by vendor.",
        "class": ATTRIBUTE_CLASS.get(attr_id, "informational"),
    }

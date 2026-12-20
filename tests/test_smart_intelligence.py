import json
from pathlib import Path

from diskpulse.core.cable import diagnose_connection
from diskpulse.core.completeness import assess_completeness
from diskpulse.core.firmware import KNOWN_BAD_FIRMWARE, check_firmware
from diskpulse.core.glossary import ATTRIBUTE_GLOSSARY, glossary_for
from diskpulse.core.mock import mock_devices, mock_smart
from diskpulse.core.models import DeviceInfo, SmartAttribute, SmartReport
from diskpulse.core.risk import plain_verdict, risk_rating
from diskpulse.core.sct import parse_sct_temperature_history, parse_smartctl_sct
from diskpulse.core.smart import parse_smartctl
from diskpulse.core.trends import (
    attribute_deltas, format_delta, predict_threshold, smart_history_points,
)
from diskpulse.core.vendors import decode_attribute, detect_vendor
from diskpulse.core.wear import estimate_ssd_wear

FIXTURES = Path(__file__).parent / "fixtures"


def attr(identifier, raw, name="test", value=100):
    return SmartAttribute(identifier, name, value=value, raw_int=raw, raw=str(raw))


# --- trends ---------------------------------------------------------------

def test_attribute_deltas_and_format_delta():
    previous = SmartReport("/dev/sdb", serial="S1", attributes=[attr(5, 2, "Reallocated_Sector_Ct")])
    current = SmartReport("/dev/sdb", serial="S1", attributes=[attr(5, 68, "Reallocated_Sector_Ct")])
    deltas = attribute_deltas(previous, current, days=9)
    assert deltas[5]["raw"] == "68"
    assert deltas[5]["current"] == 68
    assert deltas[5]["previous"] == 2
    assert deltas[5]["delta"] == 66
    assert deltas[5]["days"] == 9
    assert format_delta(0, 9) == "+0 since last scan"
    assert format_delta(66, 9) == "+66 in 9 days"
    assert format_delta(-2, 0) == "-2 since last scan"


def test_attribute_deltas_derives_days_from_raw_timestamps():
    previous = SmartReport(
        "/dev/sdb", raw={"timestamp": "2026-01-01T00:00:00+00:00"},
        attributes=[attr(5, 0)],
    )
    current = SmartReport(
        "/dev/sdb", raw={"timestamp": "2026-01-10T00:00:00+00:00"},
        attributes=[attr(5, 3)],
    )
    deltas = attribute_deltas(previous, current)
    assert deltas[5]["days"] == 9
    assert deltas[5]["delta"] == 3


def test_predict_threshold_linear_fit():
    points = [
        {"days": 0, "value": 0},
        {"days": 7, "value": 7},
        {"days": 14, "value": 14},
    ]
    assert predict_threshold(points, 70) == 8.0
    assert predict_threshold(points, 100) == 12.3
    assert predict_threshold(points, 10) == 0.0
    assert predict_threshold([{"days": 0, "value": 5}], 10) is None
    assert predict_threshold([{"days": 0, "value": 5}, {"days": 7, "value": 5}], 10) is None


def test_smart_history_points_filters_serial_and_extracts_attribute():
    store = [
        {"serial": "S1", "timestamp": "2026-01-01", "attributes": {5: {"raw_int": 1}}},
        {"serial": "S2", "timestamp": "2026-01-01", "attributes": {5: {"raw_int": 9}}},
        {"serial": "S1", "timestamp": "2026-01-02", "attributes": {5: {"raw_int": 2}}},
    ]
    points = smart_history_points(store, "S1", attr_id=5)
    assert [point["value"] for point in points] == [1, 2]
    assert points[0]["timestamp"] == "2026-01-01"
    assert smart_history_points(None, "S1") == []


# --- risk -----------------------------------------------------------------

def test_risk_rating_levels():
    assert risk_rating(SmartReport("/dev/sda")) == "healthy"
    assert risk_rating(SmartReport(
        "/dev/sda", attributes=[attr(5, 1, "Reallocated_Sector_Ct")],
    )) == "monitor"
    assert risk_rating(SmartReport(
        "/dev/sda", attributes=[attr(197, 1, "Current_Pending_Sector")],
    )) == "elevated risk"
    assert risk_rating(SmartReport(
        "/dev/sda", attributes=[attr(197, 5, "Current_Pending_Sector")],
    )) == "critical"
    assert risk_rating(SmartReport("/dev/sda", health_passed=False)) == "critical"
    assert risk_rating(SmartReport("/dev/sda", nvme={"media_errors": 1})) == "critical"


def test_plain_verdict_contains_advice_and_trend_reason():
    report = SmartReport(
        "/dev/sda", attributes=[attr(197, 1, "Current_Pending_Sector")],
    )
    verdict = plain_verdict(report)
    assert set(verdict) >= {"sentence", "reason", "action", "recheck_days"}
    assert "back up" in verdict["sentence"].lower()
    assert verdict["recheck_days"] == 7
    healthy = plain_verdict(SmartReport("/dev/sda"))
    assert healthy["recheck_days"] == 30
    with_trend = plain_verdict(
        report, trend={5: {"name": "Reallocated_Sector_Ct", "delta": 3}},
    )
    assert "increased by 3" in with_trend["reason"]


# --- vendors --------------------------------------------------------------

def test_detect_vendor():
    assert detect_vendor("Seagate IronWolf ST4000VN008") == "seagate"
    assert detect_vendor("WDC WD40EFRX-68N32N0") == "western digital"
    assert detect_vendor("Toshiba HDWD110") == "toshiba"
    assert detect_vendor("Samsung SSD 980 PRO 1TB") == "samsung"
    assert detect_vendor("Generic USB Disk") == "generic"


def test_decode_vendor_specific_error_rates():
    seagate = decode_attribute("seagate", 1, (5 << 32) | 2, "2")
    assert "Seagate" in seagate["meaning"]
    assert "2 errors" in seagate["interpretation"]
    wd = decode_attribute("western digital", 1, 12345, "12345")
    assert "not a direct error count" in wd["interpretation"].lower()
    assert decode_attribute("generic", 1, 0, "0")["interpretation"] == "No errors recorded"


def test_decode_common_attributes():
    assert "No reallocated" in decode_attribute("generic", 5, 0, "0")["interpretation"]
    assert "back up" in decode_attribute("generic", 197, 2, "2")["interpretation"].lower()
    assert "cable" in decode_attribute("generic", 199, 3, "3")["interpretation"].lower()
    temp = decode_attribute("generic", 194, 43, "43 (Min/Max 21/48)")
    assert "43" in temp["interpretation"]
    assert "hours" in decode_attribute("generic", 9, 1834, "1834")["interpretation"]
    assert "helium" in decode_attribute("generic", 22, 100, "100")["meaning"].lower()
    assert "shock" in decode_attribute("generic", 191, 150, "150")["meaning"].lower()
    assert "unsafe" in decode_attribute("generic", 174, 2, "2")["meaning"].lower()
    assert "load" in decode_attribute("generic", 193, 7221, "7221")["meaning"].lower()
    assert "retract" in decode_attribute("generic", 192, 5, "5")["meaning"].lower()
    assert "uncorrectable" in decode_attribute("generic", 198, 1, "1")["meaning"].lower()


# --- glossary -------------------------------------------------------------

def test_glossary_known_and_unknown():
    entry = glossary_for(5)
    assert entry["name"] == "Reallocated_Sector_Ct"
    assert set(entry) >= {"name", "meaning", "why", "bad_value"}
    assert glossary_for(5) is not ATTRIBUTE_GLOSSARY[5]
    unknown = glossary_for(999)
    assert "999" in unknown["name"]
    assert set(unknown) >= {"name", "meaning", "why", "bad_value"}


# --- completeness ---------------------------------------------------------

def test_completeness_complete_ata_report():
    attrs = [attr(identifier, 0) for identifier in (5, 9, 12, 194, 197, 198, 199)]
    result = assess_completeness(SmartReport("/dev/sda", attributes=attrs))
    assert result["complete"] is True
    assert result["missing"] == []
    assert result["warning"] == ""


def test_completeness_missing_attributes_and_bridge_warning():
    report = SmartReport(
        "/dev/sdb", device_type="usbjmicron",
        attributes=[attr(5, 0, "Reallocated_Sector_Ct")],
    )
    result = assess_completeness(report)
    assert result["complete"] is False
    assert any("attribute 197" in item for item in result["missing"])
    assert "USB bridge" in result["warning"]


def test_completeness_nvme_missing_fields_and_raid_warning():
    nvme = SmartReport("/dev/nvme0n1", device_type="nvme", nvme={"percentage_used": 5})
    result = assess_completeness(nvme)
    assert result["complete"] is False
    assert "data_units_written" in result["missing"]
    attrs = [attr(identifier, 0) for identifier in (5, 9, 12, 194, 197, 198, 199)]
    raid = assess_completeness(SmartReport("/dev/sda", device_type="megaraid,0", attributes=attrs))
    assert "RAID" in raid["warning"]


# --- cable ----------------------------------------------------------------

def test_cable_crc_and_usb_bottleneck():
    report = SmartReport(
        "/dev/sdb", attributes=[attr(199, 3, "UDMA_CRC_Error_Count")],
    )
    device = mock_devices()[1]
    issues = diagnose_connection(report, device)
    assert any("CRC" in item["issue"] for item in issues)
    assert any("USB" in item["issue"] for item in issues)
    assert all(set(item) >= {"issue", "likely_cause", "recommendation"} for item in issues)


def test_cable_sata_link_downgrade_and_clean_connection():
    downgraded = DeviceInfo(
        "sda", "/dev/sda", "disk",
        udev={"ID_ATA_SATA": "1", "ID_ATA_LINK_SPEED": "3.0"},
    )
    issues = diagnose_connection(SmartReport("/dev/sda"), downgraded)
    assert any("SATA link speed" in item["issue"] for item in issues)
    clean = DeviceInfo(
        "sda", "/dev/sda", "disk",
        udev={"ID_ATA_SATA": "1", "ID_ATA_LINK_SPEED": "6.0"},
    )
    assert diagnose_connection(SmartReport("/dev/sda"), clean) == []


# --- wear -----------------------------------------------------------------

def test_ssd_wear_from_nvme_percentage_and_hours():
    report = SmartReport(
        "/dev/nvme0n1", power_on_hours=1000,
        nvme={"percentage_used": 25, "data_units_written": 1000},
    )
    result = estimate_ssd_wear(report)
    assert result["remaining_life_percent"] == 75.0
    assert result["estimated_end_date"] is not None
    assert "percentage_used=25%" in result["basis"]


def test_ssd_wear_missing_data_and_ata_attribute():
    missing = estimate_ssd_wear(SmartReport("/dev/sda"))
    assert missing["remaining_life_percent"] is None
    assert missing["estimated_end_date"] is None
    assert "No SSD wear data" in missing["basis"]
    ata = SmartReport(
        "/dev/sda", power_on_hours=500,
        attributes=[attr(233, 0, "Media_Wearout_Indicator", value=90)],
    )
    result = estimate_ssd_wear(ata)
    assert result["remaining_life_percent"] == 90.0
    assert "attribute 233" in result["basis"]


def test_ssd_wear_history_rate():
    report = SmartReport("/dev/nvme0n1", nvme={"percentage_used": 20})
    history = [
        {"timestamp": "2026-01-01T00:00:00+00:00", "percentage_used": 10},
        {"timestamp": "2026-01-11T00:00:00+00:00", "percentage_used": 20},
    ]
    result = estimate_ssd_wear(report, history)
    assert result["remaining_life_percent"] == 80.0
    assert result["estimated_end_date"] is not None
    assert "history wear rate" in result["basis"]


# --- firmware -------------------------------------------------------------

def test_firmware_known_bad_and_clean():
    assert KNOWN_BAD_FIRMWARE
    bad = check_firmware("Samsung SSD 840 EVO 250GB", "EXT0BB6Q")
    assert bad["warning"] is True
    assert "840 EVO" in bad["reason"]
    clean = check_firmware("Samsung SSD 980 PRO 1TB", "5B2QGXA7")
    assert clean["warning"] is False
    assert clean["reason"]


# --- sct ------------------------------------------------------------------

def test_sct_temperature_history_parsing():
    payload = {
        "ata_sct_temperature_history": {
            "logging_interval_minutes": 60,
            "table": [
                {"interval": 0, "temperature": 38},
                {"interval": 1, "temperature": 39},
                {"interval": 2, "temperature": 40},
            ],
        },
    }
    assert parse_sct_temperature_history(payload) == [
        {"hours": 0.0, "temperature_c": 38},
        {"hours": 1.0, "temperature_c": 39},
        {"hours": 2.0, "temperature_c": 40},
    ]


def test_sct_parse_smartctl_sct_json_string_and_missing():
    payload = json.dumps({
        "ata_sct_temperature_history": {
            "logging_interval_minutes": 60,
            "table": [{"hours": 5, "temperature": 41}],
        },
    })
    assert parse_smartctl_sct(payload) == [{"hours": 5.0, "temperature_c": 41}]
    assert parse_smartctl_sct({}) == []
    assert parse_smartctl_sct("not json") == []


# --- existing fixtures / mock data ---------------------------------------

def test_fixture_smart_sata_is_healthy_and_has_no_cable_issue():
    report = parse_smartctl((FIXTURES / "smart_sata.json").read_text(), "/dev/sdb", "sat")
    assert risk_rating(report) == "healthy"
    assert diagnose_connection(report) == []
    assert plain_verdict(report)["recheck_days"] == 30


def test_mock_smart_report_works_with_new_modules():
    report = mock_smart("/dev/sdb")
    assert risk_rating(report) == "healthy"
    assert estimate_ssd_wear(report)["remaining_life_percent"] is None
    assert assess_completeness(report)["complete"] is False

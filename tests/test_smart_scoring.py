from diskpulse.core.models import Badge, ErrorLogEntry, Severity, SmartAttribute, SmartReport
from diskpulse.core.smart import parse_smartctl, score_smart


def report(attrs=(), **kwargs):
    item = SmartReport("/dev/test", attributes=list(attrs), **kwargs)
    item.score = 100
    return score_smart(item)


def attr(identifier, raw, name="test"):
    from diskpulse.core.smart import _attribute_severity
    return SmartAttribute(identifier, name, raw_int=raw, raw=str(raw),
                          severity=_attribute_severity(identifier, raw))


def test_clean_drive_scores_100():
    result = report()
    assert (result.score, result.badge) == (100, Badge.HEALTHY)


def test_pending_sectors_are_critical():
    result = report([attr(197, 2)])
    assert result.score == 75
    assert result.badge == Badge.AT_RISK
    assert result.findings[0].id == "pending_sectors"


def test_crc_only_is_interface_caution_not_media_failure():
    result = report([attr(199, 7)])
    assert result.score == 90
    assert result.badge == Badge.CAUTION
    assert result.findings[0].id == "crc_errors"
    assert "cable" in result.findings[0].recommendation


def test_large_reallocated_count_becomes_critical():
    result = report([attr(5, 17)])
    assert result.score == 70
    assert result.findings[0].severity == Severity.CRITICAL


def test_offline_uncorrectable_and_error_log_accumulate():
    result = report([attr(198, 1)], error_log=[ErrorLogEntry(error_type="UNC")])
    assert result.score == 65
    assert len(result.findings) == 2


def test_temperature_thresholds():
    assert report(temperature=50).score == 100
    assert report(temperature=51).score == 92
    assert report(temperature=61).score == 80
    assert report(temperature=61).badge == Badge.AT_RISK


def test_nvme_wear_media_and_spare_rules():
    worn = report(nvme={"percentage_used": 90})
    assert worn.score == 80
    media = report(nvme={"media_errors": 1})
    assert media.score == 75
    spare = report(nvme={"available_spare": 4, "available_spare_threshold": 10})
    assert spare.score == 75
    assert spare.badge == Badge.AT_RISK


def test_failed_overall_and_selftest_clamp_score():
    result = report(health_passed=False, self_test_log=[{"status": "Completed: read failure"}])
    assert result.score == 30
    assert result.badge == Badge.AT_RISK


def test_shock_threshold():
    assert report([attr(191, 100)]).score == 100
    assert report([attr(191, 101)]).score == 95


def test_error_counts_are_findings_even_without_detailed_entries():
    ata = parse_smartctl({"smart_status": {"passed": True},
                          "ata_smart_error_log": {"summary": {"count": 2}, "table": []}})
    nvme = parse_smartctl({"smart_status": {"passed": True},
                           "nvme_smart_health_information_log": {"num_err_log_entries": 3}})
    assert ata.error_log[0].error_type == "ATA error count"
    assert nvme.error_log[0].error_type == "NVMe error count"
    assert ata.score == nvme.score == 90

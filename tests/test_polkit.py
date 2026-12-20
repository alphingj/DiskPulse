import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_polkit_policy_allows_admin_auth_from_any_session():
    policy = ET.parse(ROOT / "polkit" / "com.diskpulse.worker.policy").getroot()
    action = policy.find("action")
    assert action is not None
    assert action.attrib["id"] == "com.diskpulse.worker"
    defaults = action.find("defaults")
    assert defaults is not None
    for key in ("allow_any", "allow_inactive", "allow_active"):
        assert defaults.findtext(key) == "auth_admin_keep"
    annotations = {item.attrib["key"]: item.text for item in action.findall("annotate")}
    assert annotations["org.freedesktop.policykit.exec.path"] == "/usr/libexec/diskpulse/worker"

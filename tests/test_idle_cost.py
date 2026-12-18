"""Nothing we deploy keeps an instance running while idle (owner rule, 2026-12-18).

Agent Runtime defaults to min_instances 1 and the UI used --min-instances 1:
both billed around the clock in an idle lab. Defaults are now 0 everywhere;
a warm instance is an explicit, temporary override for a live demo.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLOUD = ROOT / "cloud"


def test_every_adk_agent_scales_to_zero():
    configs = sorted(CLOUD.glob("*/.agent_engine_config.json"))
    assert configs
    for path in configs:
        assert json.loads(path.read_text()).get("min_instances") == 0, path.parent.name


def test_the_a2a_agent_scales_to_zero_by_default():
    source = (CLOUD / "deploy_a2a.py").read_text()
    assert 'min_instances=int(os.environ.get("AGENT_MIN_INSTANCES", "0"))' in source


def test_no_cloud_run_service_keeps_a_warm_instance_by_default():
    for script in [*CLOUD.glob("*.sh"), ROOT / "deploy_to_gcp.sh"]:
        text = script.read_text()
        for value in re.findall(r"--min-instances[ =]\"?\$?\{?([A-Za-z_0-9]+)", text):
            if value.isdigit():
                assert value == "0", f"{script.name}: --min-instances {value}"
    ui = (CLOUD / "deploy_inventory_ui.sh").read_text()
    assert 'UI_MIN_INSTANCES="${UI_MIN_INSTANCES:-0}"' in ui

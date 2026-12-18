"""No state inside compute: the cloud wiring keeps durable state in Firestore (owner rule, 2026-12-18).

The store and kill-switch code can use Firestore; these checks make sure the
deployments actually switch it on, so nothing durable lands on a Cloud Run or
Agent Runtime instance that scales to zero.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLOUD = ROOT / "cloud"


def test_the_ui_keeps_its_state_and_the_pause_record_in_firestore():
    deploy = (CLOUD / "deploy_inventory_ui.sh").read_text()
    assert "@INVENTORY_UI_STORE=firestore" in deploy
    assert "@KILL_SWITCH_STORE=firestore" in deploy
    assert "roles/datastore.user" in deploy and "ensure_firestore.sh" in deploy
    assert "google-cloud-firestore" in (CLOUD / "inventory_ui" / "requirements.txt").read_text()


def test_the_a2a_agent_claims_operations_in_firestore():
    deploy = (CLOUD / "deploy_a2a.py").read_text()
    assert 'env_vars["OPERATION_CLAIMS"] = "firestore"' in deploy
    assert '"google-cloud-firestore>=2.19"' in deploy
    main = (ROOT / "deploy_to_gcp.sh").read_text()
    assert "ensure_firestore.sh" in main
    assert '--print-principal "Procurement Agent (A2A)"' in main and "roles/datastore.user" in main


def test_no_cloud_component_writes_a_database_file():
    for path in CLOUD.rglob("*.py"):
        assert "sqlite3" not in path.read_text(), f"{path.relative_to(ROOT)} keeps state on the instance"


def test_the_firestore_database_is_created_without_paid_extras():
    script = (CLOUD / "ensure_firestore.sh").read_text()
    assert "--type=firestore-native" in script
    assert "--enable-pitr" not in script and "backup" not in script.split("set -euo")[1]

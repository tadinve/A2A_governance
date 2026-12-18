"""The reaper deletes what bills while idle, and nothing it shouldn't.

It talks to two Google APIs through an authorized session; a fake session
stands in, holding a lab project's worth of resources.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("reaper", ROOT / "cloud" / "reaper" / "reaper.py")
reaper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reaper)

NOW = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)
OLD = "2026-12-18T10:00:00.123456789Z"     # nanoseconds, as the APIs return them
FRESH = "2026-12-18T15:50:00Z"             # 10 minutes before NOW
P, R = "lab-project", "us-central1"


class Response:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body or {}, text

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, engines, services, fail_delete=()):
        self.engines, self.services, self.fail_delete = engines, services, set(fail_delete)
        self.deleted, self.delete_params = [], {}

    def get(self, url, params=None, timeout=None):
        if url.endswith("/reasoningEngines"):
            # Two pages, to prove pagination is followed.
            if not (params or {}).get("pageToken"):
                return Response(body={"reasoningEngines": self.engines[:1], "nextPageToken": "p2"})
            return Response(body={"reasoningEngines": self.engines[1:]})
        if url.endswith("/services"):
            return Response(body={"services": self.services})
        raise AssertionError(url)

    def delete(self, url, params=None, timeout=None):
        name = url.split("/v1beta1/")[-1].split("/v2/")[-1]
        if name in self.fail_delete:
            return Response(403, text="permission denied")
        self.deleted.append(name)
        self.delete_params[name] = params
        return Response(200)


def engine(n, display, changed=OLD):
    return {"name": f"projects/1/locations/{R}/reasoningEngines/{n}", "displayName": display, "updateTime": changed}


def service(name, changed=OLD):
    return {"name": f"projects/{P}/locations/{R}/services/{name}", "updateTime": changed}


@pytest.fixture
def lab():
    return FakeSession(
        engines=[engine(1, "Procurement Agent (A2A)"), engine(2, "Inventory Agent"), engine(3, "Procurement Agent")],
        services=[service("a2a-inventory-ui"), service("a2a-auth-broker"),
                  service("remote-browser-vm1")])   # the lab's own infrastructure


def run(session, **kw):
    options = {"apply": True, "min_age_minutes": 30, "keep": set(), **kw}
    return reaper.run(session, P, R, now=lambda: NOW, **options)


def test_it_deletes_this_repos_agents_and_services(lab):
    report = run(lab)
    assert sorted(r["label"] for r in report["deleted"]) == [
        "Inventory Agent", "Procurement Agent", "Procurement Agent (A2A)", "a2a-auth-broker", "a2a-inventory-ui"]
    assert len(lab.deleted) == 5
    assert report["failed"] == []


def test_agents_are_force_deleted_so_their_sessions_go_too(lab):
    run(lab)
    engines = [n for n in lab.deleted if "reasoningEngines" in n]
    assert engines and all(lab.delete_params[n] == {"force": "true"} for n in engines)


def test_by_default_it_only_says_what_it_would_delete(lab):
    report = run(lab, apply=False)
    assert lab.deleted == []
    assert len(report["would_delete"]) == 5 and report["deleted"] == []


def test_a_deployment_still_in_progress_is_not_cut_in_half():
    session = FakeSession(engines=[engine(1, "Inventory Agent", changed=FRESH)], services=[service("a2a-inventory-ui")])
    report = run(session)
    assert [r["label"] for r in report["skipped"]] == ["Inventory Agent"]
    assert "10 min ago" in report["skipped"][0]["reason"]
    assert [r["label"] for r in report["deleted"]] == ["a2a-inventory-ui"]


def test_min_age_zero_deletes_everything_including_fresh_deployments():
    session = FakeSession(engines=[engine(1, "Inventory Agent", changed=FRESH)], services=[])
    assert [r["label"] for r in run(session, min_age_minutes=0)["deleted"]] == ["Inventory Agent"]


def test_keep_protects_by_display_name_or_short_name(lab):
    report = run(lab, keep={"Inventory Agent", "a2a-auth-broker"})
    kept = sorted(r["label"] for r in report["skipped"] if r["reason"] == "in --keep")
    assert kept == ["Inventory Agent", "a2a-auth-broker"]
    assert len(lab.deleted) == 3


def test_one_failed_deletion_does_not_stop_the_rest_and_is_reported(lab):
    lab.fail_delete = {f"projects/{P}/locations/{R}/services/a2a-inventory-ui"}
    report = run(lab)
    assert [r["label"] for r in report["failed"]] == ["a2a-inventory-ui"]
    assert "403" in report["failed"][0]["error"]
    assert len(report["deleted"]) == 4


def test_the_labs_own_infrastructure_is_never_touched_by_default(lab):
    """The first dry run in the lab found remote-browser-vm1: deleting it could break the lab."""
    report = run(lab)
    assert f"projects/{P}/locations/{R}/services/remote-browser-vm1" not in lab.deleted
    assert {"label": "remote-browser-vm1", "reason": "not deployed by this repo"}.items() <= {
        **next(r for r in report["skipped"] if r["label"] == "remote-browser-vm1")}.items()


def test_all_deletes_everything_when_asked(lab):
    report = run(lab, everything=True)
    assert len(report["deleted"]) == 6 and report["scope"] == "all"


def test_an_empty_project_is_not_an_error():
    report = run(FakeSession(engines=[], services=[]))
    assert report["deleted"] == report["failed"] == report["skipped"] == []


def test_google_timestamps_with_nanoseconds_parse():
    assert reaper.parse_time(OLD) == datetime(2026, 12, 18, 10, 0, 0, 123456, tzinfo=timezone.utc)
    assert reaper.parse_time(None) is None
    assert reaper.parse_time("not a time") is None


def test_the_deploy_script_defaults_to_plan_only_on_every_even_hour():
    env = {**os.environ, "GOOGLE_CLOUD_PROJECT": "demo-project", "GOOGLE_CLOUD_LOCATION": "us-central1",
           "PATH": "/usr/bin:/bin"}
    result = subprocess.run(["bash", str(ROOT / "cloud" / "deploy_reaper.sh")],
                            capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "plan only" in result.stdout
    assert "--schedule 0\\ \\*/2\\ \\*\\ \\*\\ \\*" in result.stdout or "0 */2 * * *" in result.stdout
    assert "would run: gcloud run jobs deploy a2a-reaper" in result.stdout
    assert "REAPER_APPLY=1" in result.stdout

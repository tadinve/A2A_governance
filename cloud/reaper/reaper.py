"""Tear down the deployments that bill while idle, so a lab project costs nothing between sessions.

    python cloud/reaper/reaper.py                      # list what would be deleted (default)
    python cloud/reaper/reaper.py --apply              # delete it
    python cloud/reaper/reaper.py --apply --min-age-minutes 0   # including anything just deployed
    python cloud/reaper/reaper.py --apply --all        # every agent and service, not only this repo's

In the cloud this is the Cloud Run Job ``a2a-reaper``, started by Cloud Scheduler
at the top of every even hour (cloud/deploy_reaper.sh). Redeploy afterwards
with ``bash deploy_to_gcp.sh``: it finds agents and services by name and
recreates whatever is missing.

What it deletes, in the project and region -- only what this repo deploys:

* its **Agent Runtime deployments** (reasoningEngines named in OWNED_AGENTS),
  with ``force=true`` so their sessions go too -- agents bill while deployed;
* its **Cloud Run services** (names starting ``a2a-``) -- they scale to zero
  by default now (``UI_MIN_INSTANCES=0``), but a deploy with min-instances 1
  bills around the clock, and a clean slate is what the redeploy expects.

Anything else is left alone: a lab project also holds the lab's own
infrastructure (the first dry run found a ``remote-browser-vm1`` service), and
deleting that can break the lab. ``--all`` overrides this deliberately.

What it leaves (no idle cost, or cents per month, and needed for a redeploy):
Cloud Run *jobs* and their schedules (this job, the nightly evaluation), the
KMS key, Secret Manager secrets, Artifact Registry images, the BigQuery
dataset, log sinks, metrics, alerts and the dashboard.

Anything created or updated within ``--min-age-minutes`` (default 30) is
skipped, so a deploy that is still running is not cut in half. ``--keep``
names resources to leave alone (display name or short name).

Prints one structured log line (message REAPER_RUN) listing what was deleted,
skipped and failed; exits 1 if any deletion failed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

AIPLATFORM = "https://{region}-aiplatform.googleapis.com/v1beta1"
# The display names this repo's deploy scripts give their agents.
OWNED_AGENTS = {"Inventory Agent", "Procurement Agent", "Procurement Agent (A2A)", "Agent Identity Demo"}
OWNED_SERVICE_PREFIX = "a2a-"
RUN = "https://run.googleapis.com/v2"


def parse_time(value: str | None) -> datetime | None:
    """RFC 3339 with up to nanoseconds, as Google APIs return it."""
    if not value:
        return None
    value = re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _paged(session, url: str, key: str) -> Iterable[dict[str, Any]]:
    token = None
    while True:
        response = session.get(url, params={"pageSize": 100, **({"pageToken": token} if token else {})}, timeout=60)
        response.raise_for_status()
        body = response.json()
        yield from body.get(key, [])
        token = body.get("nextPageToken")
        if not token:
            return


def inventory(session, project: str, region: str) -> list[dict[str, Any]]:
    """Every deployment in the project and region that bills while idle."""
    found = []
    base = AIPLATFORM.format(region=region)
    for engine in _paged(session, f"{base}/projects/{project}/locations/{region}/reasoningEngines", "reasoningEngines"):
        found.append({"kind": "agent_runtime", "name": engine["name"],
                      "label": engine.get("displayName") or engine["name"].rsplit("/", 1)[-1],
                      "changed": engine.get("updateTime") or engine.get("createTime"),
                      "delete_url": f"{base}/{engine['name']}", "params": {"force": "true"}})
    for service in _paged(session, f"{RUN}/projects/{project}/locations/{region}/services", "services"):
        found.append({"kind": "cloud_run_service", "name": service["name"],
                      "label": service["name"].rsplit("/", 1)[-1],
                      "changed": service.get("updateTime") or service.get("createTime"),
                      "delete_url": f"{RUN}/{service['name']}", "params": {}})
    return found


def owned(r: dict[str, Any]) -> bool:
    if r["kind"] == "agent_runtime":
        return r["label"] in OWNED_AGENTS
    return r["label"].startswith(OWNED_SERVICE_PREFIX)


def plan(resources: list[dict[str, Any]], *, now: datetime, min_age: timedelta,
         keep: set[str], everything: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split into (to delete, skipped with a reason)."""
    delete, skipped = [], []
    for r in resources:
        short = r["name"].rsplit("/", 1)[-1]
        changed = parse_time(r.get("changed"))
        if not everything and not owned(r):
            skipped.append({**r, "reason": "not deployed by this repo"})
        elif r["label"] in keep or short in keep:
            skipped.append({**r, "reason": "in --keep"})
        elif changed and now - changed < min_age:
            minutes = int((now - changed).total_seconds() // 60)
            skipped.append({**r, "reason": f"changed {minutes} min ago (< {int(min_age.total_seconds() // 60)})"})
        else:
            delete.append(r)
    return delete, skipped


def reap(session, delete: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Start the deletions (long-running operations; not awaited)."""
    done, failed = [], []
    for r in delete:
        try:
            response = session.delete(r["delete_url"], params=r["params"], timeout=60)
            if response.status_code in (200, 202, 204, 404):   # 404: already gone
                done.append(r)
            else:
                failed.append({**r, "error": f"HTTP {response.status_code}: {response.text[:300]}"})
        except Exception as exc:  # noqa: BLE001 - one failure must not stop the rest
            failed.append({**r, "error": f"{type(exc).__name__}: {exc}"})
    return done, failed


def summary(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r[k] for k in ("kind", "label", "name", "reason", "error") if k in r}


def run(session, project: str, region: str, *, apply: bool, min_age_minutes: int,
        keep: set[str], everything: bool = False,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict[str, Any]:
    resources = inventory(session, project, region)
    delete, skipped = plan(resources, now=now(), min_age=timedelta(minutes=min_age_minutes),
                           keep=keep, everything=everything)
    done, failed = reap(session, delete) if apply else ([], [])
    return {
        "project": project, "region": region, "apply": apply,
        "min_age_minutes": min_age_minutes, "scope": "all" if everything else "this repo",
        "deleted": [summary(r) for r in done],
        "would_delete": [] if apply else [summary(r) for r in delete],
        "skipped": [summary(r) for r in skipped],
        "failed": [summary(r) for r in failed],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project", default=os.getenv("GOOGLE_CLOUD_PROJECT"))
    parser.add_argument("--region", default=os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"))
    parser.add_argument("--apply", action="store_true", default=os.getenv("REAPER_APPLY", "") in {"1", "true", "yes"})
    parser.add_argument("--min-age-minutes", type=int, default=int(os.getenv("REAPER_MIN_AGE_MINUTES", "30")))
    parser.add_argument("--keep", default=os.getenv("REAPER_KEEP", ""), help="comma-separated names to leave alone")
    parser.add_argument("--all", dest="everything", action="store_true",
                        default=os.getenv("REAPER_SCOPE", "") == "all",
                        help="delete every agent and Cloud Run service, not only this repo's")
    args = parser.parse_args(argv)
    if not args.project:
        print("Set GOOGLE_CLOUD_PROJECT or pass --project.", file=sys.stderr)
        return 2
    region = "us-central1" if args.region == "global" else args.region

    import google.auth
    import google.auth.transport.requests
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    session = google.auth.transport.requests.AuthorizedSession(credentials)

    report = run(session, args.project, region, apply=args.apply, min_age_minutes=args.min_age_minutes,
                 keep={k.strip() for k in args.keep.split(",") if k.strip()}, everything=args.everything)
    severity = "ERROR" if report["failed"] else "NOTICE"
    print(json.dumps({"severity": severity, "message": "REAPER_RUN", "reaper": report}, sort_keys=True), flush=True)

    say = lambda text: print(text, file=sys.stderr)  # noqa: E731
    say(f"{'Deleting' if args.apply else 'Plan only (pass --apply)'}: project {args.project}, region {region}")
    for title, key in (("deleted", "deleted"), ("would delete", "would_delete"),
                       ("skipped", "skipped"), ("FAILED", "failed")):
        for r in report[key]:
            extra = f"  ({r.get('reason') or r.get('error')})" if r.get("reason") or r.get("error") else ""
            say(f"  {title:13} {r['kind']:18} {r['label']}{extra}")
    if not any(report[k] for k in ("deleted", "would_delete", "skipped", "failed")):
        say("  nothing deployed: nothing to do")
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

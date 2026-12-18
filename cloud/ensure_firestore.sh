#!/usr/bin/env bash
# Create the project's Firestore database once: Native mode, Standard edition,
# in the deployment region. Safe to re-run.
#
#   bash cloud/ensure_firestore.sh <project> <region>
#
# Design rule: no state inside compute. The purchasing UI (runs, drafts,
# approvals, submission claims), the operator pause record and the A2A agent's
# operation claims live here. Firestore bills per operation and storage, with
# no idle compute, and the free tier (one database per project) covers a demo.
# Left off on purpose (they cost extra): point-in-time recovery, backups.
# The location cannot be changed after creation.
set -euo pipefail
PROJECT_ID="${1:?usage: ensure_firestore.sh <project> <region>}"
REGION="${2:?usage: ensure_firestore.sh <project> <region>}"

gcloud services enable firestore.googleapis.com --project "$PROJECT_ID" --quiet
if gcloud firestore databases describe --database="(default)" --project "$PROJECT_ID" >/dev/null 2>&1; then
  echo "    Firestore (default) exists"
else
  gcloud firestore databases create --database="(default)" --location="$REGION" \
    --type=firestore-native --project "$PROJECT_ID" --quiet
  echo "    created Firestore (default) in $REGION"
fi

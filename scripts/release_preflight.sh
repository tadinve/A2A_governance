#!/usr/bin/env bash
# Before any deploy: prove the commit about to ship passed every gate, and write
# the release record that becomes the annotated tag's message (GOV-14).
#
#   bash scripts/release_preflight.sh            # checks + prints the record
#   bash scripts/release_preflight.sh --tag      # also creates the annotated tag release-<date>-<sha>
#
# It never deploys. Deploying stays a separate, human step: bash deploy_to_gcp.sh <project>.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export UV_PROJECT_ENVIRONMENT="$HOME/venv/a2agov"
fail() { echo "PREFLIGHT FAILED: $*" >&2; exit 1; }

[[ -z "$(git status --porcelain --untracked-files=no)" ]] || fail "uncommitted changes; ship only committed code"
SHA="$(git rev-parse --short HEAD)"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"

echo "== tests"
TESTS="$(uv run --frozen pytest -q 2>&1 | tail -1)"
echo "   $TESTS"
[[ "$TESTS" == *passed* && "$TESTS" != *failed* && "$TESTS" != *error* ]] || fail "tests: $TESTS"

echo "== golden-dataset gate"
uv run --frozen python scripts/run_offline_eval.py >/dev/null || fail "golden-dataset gate"
EVAL="$(python3 - <<'PY'
import json
r = json.load(open("evidence/eval_results.json"))
print("%s/%s score %s golden %s" % (r["passed"], r["total"], r["score"], r["golden_sha256"][:12]))
PY
)"
echo "   $EVAL"

echo "== end-to-end demo"
bash scripts/verify.sh >/dev/null 2>&1 || fail "scripts/verify.sh"
echo "   Verification passed."

CI="not checked (gh not available)"
if command -v gh >/dev/null 2>&1; then
  CI="$(gh run list --commit "$(git rev-parse HEAD)" --workflow ci --json conclusion --jq '.[0].conclusion' 2>/dev/null || true)"
  CI="${CI:-no CI run for this commit}"
fi

RECORD="Release $SHA from $BRANCH

Gates passed on $(date -u +%Y-%m-%dT%H:%MZ):
  tests:          $TESTS
  golden dataset: $EVAL
  verify.sh:      Verification passed
  CI:             $CI
Approved by: ${RELEASE_APPROVER:-<set RELEASE_APPROVER>}
Rollback: docs/RELEASE.md section 4; previous release tag: $(git describe --tags --abbrev=0 --match 'release-*' 2>/dev/null || echo none)"
echo
echo "$RECORD"

if [[ "${1:-}" == "--tag" ]]; then
  [[ -n "${RELEASE_APPROVER:-}" ]] || fail "set RELEASE_APPROVER to the person approving this release"
  TAG="release-$(date -u +%Y%m%d)-$SHA"
  git tag -a "$TAG" -m "$RECORD"
  echo; echo "Tagged $TAG. Push it with: git push origin $TAG"
fi

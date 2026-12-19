#!/usr/bin/env bash
# Runs every quality gate locally, before a push: the checks of
# .github/workflows/ci.yml plus the Jenkins security gates, with the same
# images and pass rules as the Jenkins shared library:
#   OSV     fails on a finding with CVSS >= 7.0, or with no score
#   Semgrep fails on a rule at level error
#   Trivy   fails on any HIGH or CRITICAL in the built image
# A check that crashes, or leaves no readable report, fails too.
# Gates a clean `git archive` of REF (default HEAD, so commit first) in a temp
# dir. Nothing is uploaded; images, packages and vulnerability data are pulled.
#
#   scripts/quality-gate.sh               # gate HEAD
#   scripts/quality-gate.sh origin/main
#   KEEP=1 scripts/quality-gate.sh        # keep the reports of a passing run
# Needs: docker, uv, node/npm, jq.
set -uo pipefail

REPO="$(git rev-parse --show-toplevel)" || exit 2
SHA="$(git -C "$REPO" rev-parse --short=8 "${1:-HEAD}^{commit}")" || exit 2
WORK="$(mktemp -d)" || exit 2
OUT="$WORK/out"
IMAGE="agentic-job-applier-quality-gate:$SHA-$$"
failed=1

cleanup() {
  docker rmi -f "$IMAGE" >/dev/null 2>&1
  rm -rf "$WORK/src" "$WORK/ci"
  if [ "${KEEP:-}" = 1 ] || [ "$failed" = 1 ]; then echo "reports kept in $OUT"; else rm -rf "$WORK"; fi
}
trap cleanup EXIT

# src is only scanned; ci gets .venv and node_modules, which must not be scanned
mkdir -p "$WORK/src" "$WORK/ci" "$OUT"
git -C "$REPO" archive "$SHA" | tee >(tar -x -C "$WORK/ci") | tar -x -C "$WORK/src" || exit 2
echo "Gating agentic-job-applier @ $SHA"

# run NAME CMD...: log to NAME.log, exit status to NAME.rc (no rc file = it never finished)
run() {
  local name="$1"; shift
  "$@" >"$OUT/$name.log" 2>&1
  echo $? >"$OUT/$name.rc"
}

backend() {
  cd "$WORK/ci" || return
  run uv-sync uv sync --locked
  run pytest uv run --frozen pytest -q &
  run mypy uv run --frozen mypy &
  wait
}

dashboard() {
  cd "$WORK/ci/dashboard" || return
  run npm-ci npm ci
  for script in lint typecheck test build; do run "dashboard-$script" npm run "$script"; done
}

backend &
dashboard &
run osv docker run --rm -v "$WORK/src:/src:ro" -v "$OUT:/out" ghcr.io/google/osv-scanner:v2.7.0 \
  scan source -r /src --format sarif --output /out/osv.sarif &
# capped so a scan cannot starve other containers on this machine
run semgrep docker run --rm --memory 5g -v "$WORK/src:/src:ro" -v "$OUT:/out" semgrep/semgrep:1.182.1 \
  semgrep scan --jobs 4 --config p/default --metrics=off --sarif --output /out/semgrep.sarif /src &
run build docker build --pull -t "$IMAGE" "$WORK/src" &
wait

ignore=()
[ -f "$WORK/src/.trivyignore.yaml" ] && ignore=(--ignorefile /src/.trivyignore.yaml)
run trivy docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivycache:/root/.cache \
  -v "$WORK/src:/src:ro" -v "$OUT:/out" aquasec/trivy:0.76.1 \
  image --cache-backend memory --scanners vuln --severity CRITICAL,HIGH,MEDIUM --exit-code 0 \
  ${ignore[@]+"${ignore[@]}"} --format json --output /out/trivy.json "$IMAGE"

failed=0
fail() { echo "FAIL $1"; failed=1; }

# exited NAME [MAX]: passes when NAME finished with a status of at most MAX (default 0)
exited() {
  local rc; rc="$(cat "$OUT/$1.rc" 2>/dev/null)"
  [ "${rc:-999}" -le "${2:-0}" ] && return
  fail "$1: exited ${rc:-without a status} (see $OUT/$1.log)"
  return 1
}

# judge NAME REPORT FILTER: FILTER lists the failing findings; jq -e fails on an empty or odd report
judge() {
  local findings
  if ! findings="$(jq -er "[$3] | unique | join(\"\n\")" "$OUT/$2" 2>>"$OUT/$1.log")"; then
    fail "$1: unreadable report (see $OUT/$1.log)"
  elif [ -n "$findings" ]; then
    fail "$1: $(wc -l <<<"$findings" | tr -d ' ') failing"; echo "$findings"
  else
    echo "PASS $1"
  fi
}

for name in uv-sync pytest mypy npm-ci dashboard-lint dashboard-typecheck dashboard-test dashboard-build build; do
  exited "$name" && echo "PASS $name"
done

# osv-scanner exits 1 for findings; above that the tool failed
exited osv 1 && judge osv osv.sarif '
  .runs[] | (reduce (.tool.driver.rules // [])[] as $r ({};
    .[$r.id] = ($r.properties["security-severity"] // null | tonumber? // null))) as $cvss
  | .results[]? | select((.suppressions // []) == []) | select($cvss[.ruleId] == null or $cvss[.ruleId] >= 7)
  | "  \($cvss[.ruleId] // "no score")\t\(.ruleId)\t\(.message.text | split("\n")[0] | .[0:100])"'

exited semgrep && judge semgrep semgrep.sarif '
  .runs[] | (reduce (.tool.driver.rules // [])[] as $r ({}; .[$r.id] = $r.defaultConfiguration.level)) as $level
  | .results[]? | select((.suppressions // []) == []) | select($level[.ruleId] == "error")
  | "  \(.ruleId)\t\(.locations[0].physicalLocation | "\(.artifactLocation.uri):\(.region.startLine)")"'

exited trivy && judge trivy trivy.json '
  if .SchemaVersion then .Results[]? else error("not a Trivy report") end
  | .Target as $t | .Vulnerabilities[]? | select(.Severity == "HIGH" or .Severity == "CRITICAL")
  | "  \(.Severity)\t\(.VulnerabilityID)\t\(.PkgName) \(.InstalledVersion) -> \(.FixedVersion // "no fix")\t\($t)"'

[ "$failed" = 0 ] && echo "Quality gate passed @ $SHA" || echo "Quality gate FAILED @ $SHA"
exit "$failed"

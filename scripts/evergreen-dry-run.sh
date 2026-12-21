#!/usr/bin/env bash
# Evergreen dry run from your own machine: lists which repos have no
# Dependabot config and would get a PR, without creating anything.
# Uses your gh login (read only). UPDATE_EXISTING is off here on purpose,
# so repos that already have a dependabot.yml show up as such.
#
# Usage: ./scripts/evergreen-dry-run.sh <organization>
# Output (in ~/Claude/fundacion29/evergreen-dry-run/):
#   evergreen.log   full Evergreen output
#   summary.md      table per repo, ready for the email
set -euo pipefail
export GH_PAGER=cat

ORG="${1:?Usage: $0 <organization>}"
EVERGREEN_VERSION="v2.3.13"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$HOME/Claude/fundacion29/evergreen-dry-run"
mkdir -p "$WORK"

command -v uv >/dev/null || { echo "❌ Install uv first: brew install uv"; exit 1; }
TOKEN="$(gh auth token 2>/dev/null || true)"
if [ -z "$TOKEN" ]; then
  echo "❌ gh has no usable token. Output of gh auth status:"; gh auth status || true; exit 1
fi

if [ ! -d "$WORK/evergreen" ]; then
  git clone -q --depth 1 --branch "$EVERGREEN_VERSION" \
    https://github.com/github-community-projects/evergreen.git "$WORK/evergreen"
fi

cd "$WORK/evergreen"
uv sync -q

echo "🌲 Evergreen dry run for $ORG..."
GH_TOKEN="$TOKEN" \
ORGANIZATION="$ORG" \
DRY_RUN=true \
TYPE=pull \
TITLE="📦 Enable Dependabot version updates" \
UPDATE_EXISTING=false \
GROUP_DEPENDENCIES=true \
LABELS="📦 dependencies" \
SCHEDULE=weekly \
SCHEDULE_DAY=monday \
ENABLE_SECURITY_UPDATES=false \
DEPENDABOT_CONFIG_FILE="$REPO_ROOT/config/dependabot-extra.yml" \
  uv run python3 ./evergreen.py 2>&1 | tee "$WORK/evergreen.log"

python3 "$REPO_ROOT/scripts/evergreen_summary.py" "$WORK/evergreen.log" > "$WORK/summary.md"
echo
echo "✅ Done:"
echo "   $WORK/evergreen.log"
echo "   $WORK/summary.md"

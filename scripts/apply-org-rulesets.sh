#!/usr/bin/env bash
# Crea o actualiza los rulesets de la organización a partir de config/rulesets/*.json.
# Uso: ./scripts/apply-org-rulesets.sh [organización]   (DRY_RUN=true solo muestra lo que haría)
set -euo pipefail
export GH_PAGER=cat
ORG="${1:-foundation29org}"
DIR="$(cd "$(dirname "$0")/.." && pwd)/config/rulesets"

for file in "$DIR"/*.json; do
  name=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$file")
  id=$(gh api "orgs/$ORG/rulesets" --paginate --jq ".[] | select(.name == \"$name\") | .id" | head -1)
  if [ "${DRY_RUN:-false}" = "true" ]; then
    echo "🧪 $( [ -n "$id" ] && echo "Actualizaría #$id" || echo "Crearía" ): $name"
    continue
  fi
  if [ -n "$id" ]; then
    gh api -X PUT "orgs/$ORG/rulesets/$id" --input "$file" --jq '"✅ Actualizado #\(.id): \(.name) (\(.enforcement))"'
  else
    gh api -X POST "orgs/$ORG/rulesets" --input "$file" --jq '"✅ Creado #\(.id): \(.name) (\(.enforcement))"'
  fi
done

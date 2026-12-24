#!/usr/bin/env bash
# Run from the repository root with the deployment step environment.
set -euo pipefail
mode="$DEPLOYMENT_MODE"
project_name="$INPUT_PROJECT_NAME"
branch_name="$INPUT_BRANCH_NAME"
git check-ref-format "refs/heads/${branch_name}" >/dev/null || { echo "::error::Invalid MiSub branch name"; exit 1; }
db_name="${MISUB_D1_DATABASE_NAME:-$project_name}"
db_binding="${MISUB_D1_DATABASE_BINDING:-MISUB_DB}"
topology_path="${RUNNER_TEMP}/topology.yaml"
resource_state_path="${RUNNER_TEMP}/cloud-resources.json"
runtime_config_path="${RUNNER_TEMP}/misub-wrangler.runtime.jsonc"
manifest_path="${RUNNER_TEMP}/deployment-manifest.json"
backup_path="${RUNNER_TEMP}/misub-before-update-${GITHUB_RUN_ID}.age"

python scripts/materialize-cloud-topology.py \
  --base topology.example.yaml \
  --output "$topology_path" \
  --pages-project "$project_name" \
  --d1-database "$db_name"
"${RUNNER_TEMP}/easyproxyctl" cloud "$mode" \
  --topology "$topology_path" \
  --state-output "$resource_state_path" \
  --wrangler-dir upstreams/misub \
  --production-branch "$branch_name"

db_id="$(python -c "import json,sys; print(json.load(open(sys.argv[1], encoding='utf-8'))['d1']['id'])" "$resource_state_path")"
pages_id="$(python -c "import json,sys; print(json.load(open(sys.argv[1], encoding='utf-8'))['pages']['id'])" "$resource_state_path")"
deployment_name="$(python -c "import json,sys; print(json.load(open(sys.argv[1], encoding='utf-8'))['deployment_name'])" "$resource_state_path")"
python "${GITHUB_WORKSPACE}/scripts/materialize-misub-wrangler.py" \
  --base-config "${GITHUB_WORKSPACE}/upstreams/misub/wrangler.jsonc" \
  --output "$runtime_config_path" \
  --project-name "$project_name" \
  --deployment-name "$deployment_name" \
  --public-url "${MISUB_PUBLIC_URL}" \
  --callback-url "${MISUB_CALLBACK_URL}" \
  --d1-binding "$db_binding" \
  --d1-database-name "$db_name" \
  --d1-database-id "$db_id"

"${RUNNER_TEMP}/easyproxyctl" manifest build \
  --topology "$topology_path" \
  --output "$manifest_path" \
  --resource-id "pages=$pages_id" \
  --resource-id "d1=$db_id"
"${RUNNER_TEMP}/easyproxyctl" cloud verify \
  --topology "$topology_path" \
  --manifest "$manifest_path" \
  --state-output "$resource_state_path" \
  --wrangler-config "$runtime_config_path" \
  --wrangler-dir upstreams/misub

echo "project_name=$project_name" >> "$GITHUB_OUTPUT"
echo "branch_name=$branch_name" >> "$GITHUB_OUTPUT"
echo "database_name=$db_name" >> "$GITHUB_OUTPUT"
echo "database_id=$db_id" >> "$GITHUB_OUTPUT"
echo "topology_path=$topology_path" >> "$GITHUB_OUTPUT"
echo "manifest_path=$manifest_path" >> "$GITHUB_OUTPUT"
echo "backup_path=$backup_path" >> "$GITHUB_OUTPUT"
echo "runtime_config_path=$runtime_config_path" >> "$GITHUB_OUTPUT"

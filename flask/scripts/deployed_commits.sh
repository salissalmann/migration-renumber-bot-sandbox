#!/usr/bin/env bash
# ALE-1811: the commits GitHub recorded as deployed (Deployments API), so the
# migration scripts know what already ran on qa/uat/prod2. Deploys are manual
# runs of deploy.yml from main, Release-* or hotfix branches; the deployment
# record (environment + sha) is the only reliable answer, not a branch name.
#
# Prints "env=sha env=sha ..." (the last deployments of each environment, newest
# first, as the API returns them: check-deployed reads the first one per environment)
# and fetches those commits so they can be read. Needs GH_TOKEN with
# deployments: read and GITHUB_REPOSITORY. Environments: MIGRATION_DEPLOYED_ENVIRONMENTS
# (default "qa uat prod2"); how many records per environment: MIGRATION_DEPLOYED_DEPTH
# (default 100, the API maximum). Each deploy run writes 2 records (ALE-1850).
set -euo pipefail

out=()
for environment in ${MIGRATION_DEPLOYED_ENVIRONMENTS:-qa uat prod2}; do
  shas="$(gh api "repos/$GITHUB_REPOSITORY/deployments?environment=$environment&per_page=${MIGRATION_DEPLOYED_DEPTH:-100}" \
            --jq '.[].sha' 2>/dev/null | awk '!seen[$0]++' || true)"
  for sha in $shas; do
    if git cat-file -e "$sha^{commit}" 2>/dev/null || git fetch -q origin "$sha" 2>/dev/null; then
      out+=("$environment=$sha")
    else
      echo "::warning::deployed commit $sha ($environment) could not be fetched; skipped" >&2
    fi
  done
done
echo "${out[*]:-}"

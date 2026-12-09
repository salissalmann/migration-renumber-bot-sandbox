#!/usr/bin/env bash
# ALE-1811: the body of .github/workflows/migration-renumber-bot.yml.
#
# Runs after a push to main. If the merge left two migrations with the same
# number (or a gap), renumbers the migrations of the PR(s) that just merged so
# they follow main, pushes that one commit to main, and comments on each PR
# that was renumbered. Open PRs are never touched.
#
# Needs: git checkout of the repo (full history) with push rights to main,
# `gh` logged in (GH_TOKEN), GITHUB_REPOSITORY, python3.
# Exit code: 0 when main is valid at the end, 1 when a person is needed.
set -euo pipefail

BRANCH="${BRANCH:-main}"
DOCS="docs/ALE-1811-migration-renumbering.md"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

field() {  # field <json> <key>
  python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get(sys.argv[2], ""))' "$1" "$2"
}

pr_for_commit() {  # the PR a merge commit came from (empty if none)
  gh api "repos/$GITHUB_REPOSITORY/commits/$1/pulls" --jq '.[0].number // empty' 2>/dev/null || true
}

result="$(python3 "$here/rococo_migration_numbers.py" repair --push --branch "$BRANCH")"
echo "$result"
status="$(field "$result" status)"

case "$status" in
  ok|renumbered)
    bot_commit="$(git rev-parse HEAD)"
    python3 -c 'import json,sys; [print("::warning::" + w) for w in json.loads(sys.argv[1]).get("warnings", [])]' "$result"
    # One comment per merged PR: its renumbered files and the migrations it backed out.
    lines_file="${RUNNER_TEMP:-/tmp}/ale1811-lines.tsv"
    python3 - "$result" <<'PY' > "$lines_file"
import json, sys
r = json.loads(sys.argv[1])
for old, new, commit in r["renamed"]:
    print(f"{commit}\t- `{old}` → `{new}`")
for name, how, undo, commit in r["reverted"]:
    if how == "dropped":
        print(f"{commit}\t- `{name}` was backed out. It never reached uat/prod2, so it was dropped (any later migrations moved up, listed here).")
    else:
        print(f"{commit}\t- `{name}` was backed out after it reached uat/prod2. Databases ran it, so it stays and `{undo}` undoes it on every database.")
PY
    if [ ! -s "$lines_file" ]; then
      echo "Migration chain on $BRANCH is valid; nothing to do."
      exit 0
    fi
    # Commit -> PR (a rebase merge brings several commits of one PR), then one comment per PR.
    by_pr="${RUNNER_TEMP:-/tmp}/ale1811-by-pr.tsv"
    : > "$by_pr"
    for commit in $(cut -f1 "$lines_file" | awk '!seen[$0]++'); do
      pr="$(pr_for_commit "$commit")"
      [ -n "$pr" ] || { echo "::warning::no PR found for $commit"; pr="none"; }
      awk -F'\t' -v c="$commit" -v p="$pr" '$1 == c { print p "\t" $2 }' "$lines_file" >> "$by_pr"
    done
    for pr in $(cut -f1 "$by_pr" | awk '!seen[$0]++'); do
      lines="$(awk -F'\t' -v p="$pr" '$1 == p { print $2 }' "$by_pr")"
      echo "::notice::migrations fixed (PR $pr):"$'\n'"$lines"
      [ "$pr" != "none" ] || continue
      gh pr comment "$pr" --body "<!-- ale-1811-migration-renumber -->
I fixed the migration numbers on \`$BRANCH\` after this merge (commit $bot_commit):
$lines

Nothing to do in this PR. **If you ran these migrations on your local database**, roll them back *before* you pull \`$BRANCH\` (\`rococo-postgres rb\` once per migration, with this branch still checked out), then pull and restart. See $DOCS." >/dev/null
    done
    ;;

  backout|invalid|push_rejected)
    detail="$(field "$result" detail)"
    echo "::error::Migration renumber bot needs a person ($status): $detail"
    pr="$(pr_for_commit "$(git rev-parse "origin/$BRANCH")")"
    if [ -n "$pr" ]; then
      gh pr comment "$pr" --body "<!-- ale-1811-migration-renumber -->
After this merge the migration chain on \`$BRANCH\` is broken and I could not fix it (**$status**):

\`\`\`
$detail
\`\`\`

Containers built from \`$BRANCH\` now refuse to migrate until this is fixed. See $DOCS." >/dev/null || true
    fi
    exit 1
    ;;

  *)
    echo "::error::unexpected result: $result"
    exit 1
    ;;
esac

#!/usr/bin/env bash
# ALE-1811: the body of .github/workflows/migration-renumber-bot.yml.
#
# Runs after a push to main. If the merge left migrations that do not follow
# main's chain, renumbers the migrations of the PR(s) that just merged, pushes
# that one commit to main, and comments on each PR that was renumbered. Open
# PRs are never touched. A backed-out migration that ran on a deployment (or
# that others follow) is put back unchanged and flagged for a person; the bot
# never writes a migration that undoes one (ALE-1850).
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
    # HEAD is the bot's commit when it changed files; otherwise the merge itself (nothing to rename).
    if [ "$(git log -1 --format=%an HEAD)" = "$(git config user.name)" ]; then
      bot_commit="$(git rev-parse HEAD)"; merged="$(git rev-parse HEAD^1)"
      intro="I fixed the migration files on \`$BRANCH\` after this merge (commit $bot_commit):"
    else
      bot_commit=""; merged="$(git rev-parse HEAD)"
      intro="Migrations on \`$BRANCH\` after this merge (no file needed renaming):"
    fi
    python3 -c 'import json,sys; [print("::warning::" + w) for w in json.loads(sys.argv[1]).get("warnings", [])]' "$result"
    alerts="$(python3 -c 'import json,sys; print("\n".join(json.loads(sys.argv[1]).get("alerts", [])))' "$result")"
    [ -z "$alerts" ] || while IFS= read -r a; do echo "::error::$a"; done <<< "$alerts"
    # One comment per merged PR: its renumbered files and the migrations it backed out.
    lines_file="${RUNNER_TEMP:-/tmp}/ale1811-lines.tsv"
    python3 - "$result" <<'PY' > "$lines_file"
import json, sys
r = json.loads(sys.argv[1])
for old, new, commit in r["renamed"]:
    print(f"{commit}\t- `{old}` → `{new}`")
kept = []
for name, how, where, commit in r["reverted"]:
    if how == "removed":
        print(f"{commit}\t- `{name}` was backed out. It never ran on qa, uat or prod2, so it stays removed.")
    else:
        kept.append(f"{name} was backed out")
        alert = next((a for a in r.get("alerts", []) if a.startswith(f"{name} was backed out")), "")
        print(f"{commit}\t- **Needs a person:** {alert}.")
for alert in r.get("alerts", []):
    if not alert.startswith(tuple(kept)) or not kept:
        print(f"\t- **Needs a person:** {alert}")
PY
    if [ ! -s "$lines_file" ]; then
      echo "Migration chain on $BRANCH is valid; nothing to do."
      exit 0
    fi
    # Commit -> PR (a rebase merge brings several commits of one PR), then one comment per PR.
    # A commit with no PR (a direct push, a bot commit) is reported on the PR that triggered this run.
    footer="Nothing to do in this PR."
    [ -z "$alerts" ] || footer="Someone has to act on the lines marked **Needs a person**; the bot changed no schema."
    by_pr="${RUNNER_TEMP:-/tmp}/ale1811-by-pr.tsv"
    : > "$by_pr"
    trigger_pr="$(pr_for_commit "$merged")"
    while IFS= read -r commit; do
      pr=""
      [ -z "$commit" ] || pr="$(pr_for_commit "$commit")"
      [ -n "$pr" ] || pr="${trigger_pr:-none}"
      [ "$pr" != "none" ] || echo "::warning::no PR found for ${commit:-a moved migration}"
      awk -F'\t' -v c="$commit" -v p="$pr" '$1 == c { print p "\t" $2 }' "$lines_file" >> "$by_pr"
    done < <(cut -f1 "$lines_file" | awk '!seen[$0]++')
    for pr in $(cut -f1 "$by_pr" | awk '!seen[$0]++'); do
      lines="$(awk -F'\t' -v p="$pr" '$1 == p { print $2 }' "$by_pr")"
      rollback=""  # only renamed or removed migrations change anything on a local database
      case "$lines" in *"→"*|*"stays removed"*)
        rollback=" **If you ran these migrations on your local database**, roll them back *before* you pull \`$BRANCH\` (\`rococo-postgres rb\` once per migration, with this branch still checked out), then pull and restart." ;;
      esac
      echo "::notice::migrations fixed (PR $pr):"$'\n'"$lines"
      [ "$pr" != "none" ] || continue
      gh pr comment "$pr" --body "<!-- ale-1811-migration-renumber -->
$intro
$lines

$footer$rollback See $DOCS." >/dev/null
    done
    # A renamed or backed-out migration that ran on a deployment: main stays one chain, but a person must act.
    [ -z "$alerts" ] || exit 1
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

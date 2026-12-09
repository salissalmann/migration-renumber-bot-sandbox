#!/usr/bin/env python3
"""ALE-1811: Rococo migration numbers are assigned when a PR merges.

Rococo migrations form a linked list: `0000000474_0000000473_migration.py`
has `revision = "0000000474"` and `down_revision = "0000000473"`, and Rococo
walks from one to the next. PRs merge in a different order than they were
written, so the number a developer picks is only a suggestion. After a PR
merges, `repair` gives that PR's migrations the next free numbers on main.
Other open PRs are not touched; they are renumbered when they merge.

Commands (run from the repository root or anywhere inside it):

  check --base REF   PR check. Fails only on what the renumbering cannot fix:
                     a malformed migration file, a new file without a ticket
                     in its name (two PRs adding the same file name is a git
                     conflict the bot cannot reach), or a migration already
                     on REF (merged) that was edited, renamed or deleted. A
                     number clash with main is fine: it is a note.
  check --strict     The chain in the working tree must be one linked list:
                     no two files with the same revision or the same
                     down_revision, every file reachable from 0000000000.
  repair             Find the newest main commit whose chain was valid and
                     renumber every migration added after it, in the order
                     the PRs merged, to follow that chain. Prints JSON.
                     --commit commits the change, --push repairs
                     origin/main, commits and pushes (retrying if main moved
                     meanwhile). Without either, only the working tree
                     changes: CI on a PR uses that to test the PR exactly as
                     it will be numbered after the merge.

Reverts. A migration that was on main and is gone (a PR was backed out):
  * never reached a deployed branch (origin/uat, origin/prod2): it is dropped
    and the migrations after it are renumbered to close the gap;
  * reached one: databases have run it, so its file is put back and a new
    migration is added at the end that runs its downgrade. Fresh and existing
    databases end with the same schema.
The bot keeps the last main commit it checked in the tag
`migration-bot/checked`, so it also sees the newest migration being reverted
(the chain still looks valid then).

  revert MERGE_SHA   Make a revert commit of a merged PR on the current
                     branch. Unlike GitHub's Revert button this works when
                     the bot renamed the PR's migrations after the merge.

Standard library only.
"""
import argparse
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

MIGRATIONS_PATH = "flask/app/migrations"
FILE_RE = re.compile(r"^(\d{10})_(\d{10})_([A-Za-z0-9_]+)\.py$")
NUMBER_RE = re.compile(r"^\d{10}$")
ROOT_PARENT = "0000000000"
COMMIT_MESSAGE = "chore(migrations): renumber migrations to follow main"
# Branches deploys run from (.github/workflows/deploy.yml). Override with
# MIGRATION_DEPLOYED_BRANCHES="uat prod2".
DEPLOYED_BRANCHES = tuple(os.environ.get("MIGRATION_DEPLOYED_BRANCHES", "uat prod2").split())
STATE_TAG = "migration-bot/checked"


@dataclass
class Migration:
    name: str
    revision: object = None
    down_revision: object = None
    source: str = field(default="", repr=False, compare=False)
    error: str = ""

    @property
    def suffix(self) -> str:
        m = FILE_RE.match(self.name)
        return m.group(3) if m else "migration"


class MigrationError(Exception):
    pass


class Backout(MigrationError):
    """A merged migration is gone where reverts are not allowed (a developer's branch)."""


def _is_migration_file(name: str) -> bool:
    return name.endswith(".py") and name != "__init__.py" and not name.startswith("_")


def parse_migration(name: str, source: str) -> Migration:
    m = Migration(name=name, source=source)
    try:
        # A few old files start with a UTF-8 byte-order mark; Python runs them fine.
        tree = ast.parse(source.lstrip("\ufeff"), filename=name)
    except SyntaxError as exc:
        m.error = f"cannot parse ({exc.msg}, line {exc.lineno})"
        return m
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("revision", "down_revision"):
                try:
                    values.setdefault(node.targets[0].id, []).append(ast.literal_eval(node.value))
                except ValueError:
                    values.setdefault(node.targets[0].id, []).append(None)
    for key in ("revision", "down_revision"):
        found = values.get(key, [])
        if len(found) != 1 or not isinstance(found[0], str) or not NUMBER_RE.match(found[0]):
            m.error = f'needs exactly one line {key} = "<10-digit number>"'
            return m
    m.revision, m.down_revision = values["revision"][0], values["down_revision"][0]
    if int(m.revision) <= int(m.down_revision):
        m.error = f"revision {m.revision} must be greater than down_revision {m.down_revision}"
        return m
    match = FILE_RE.match(name)
    if not match:
        m.error = "file name must be <revision>_<down_revision>_<name>.py"
    elif (match.group(1), match.group(2)) != (m.revision, m.down_revision):
        m.error = f"file name says {match.group(1)}_{match.group(2)} but the file says {m.revision}_{m.down_revision}"
    return m


def load_directory(directory: Path) -> list:
    return [
        parse_migration(p.name, p.read_bytes().decode("utf-8"))
        for p in sorted(Path(directory).iterdir())
        if p.is_file() and _is_migration_file(p.name)
    ]


def git(repo: Path, *args, check=True) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", *args], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and result.returncode != 0:
        raise MigrationError(f"git {' '.join(args)} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


def _ls_tree(repo: Path, ref: str) -> list:
    """[(blob id, name)] of the migration files at ref (empty if the folder is missing)."""
    out = git(repo, "ls-tree", f"{ref}:{MIGRATIONS_PATH}", check=False)
    if out.returncode != 0:
        return []
    entries = []
    for line in out.stdout.splitlines():
        meta, name = line.split("\t", 1)
        _, kind, blob = meta.split()
        if kind == "blob" and _is_migration_file(name):
            entries.append((blob, name))
    return entries


def list_ref(repo: Path, ref: str) -> list:
    return [name for _, name in _ls_tree(repo, ref)]


_BLOB_CACHE = {}


def load_ref(repo: Path, ref: str) -> list:
    """All migrations at ref, read with one `git cat-file --batch` call."""
    entries = _ls_tree(repo, ref)
    missing = [blob for blob, _ in entries if blob not in _BLOB_CACHE]
    if missing:
        out = subprocess.run(
            ["git", "cat-file", "--batch"], cwd=repo, input="\n".join(missing).encode() + b"\n",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout
        pos = 0
        for blob in missing:
            header_end = out.index(b"\n", pos)
            size = int(out[pos:header_end].split()[2])
            _BLOB_CACHE[blob] = out[header_end + 1:header_end + 1 + size].decode("utf-8")
            pos = header_end + 1 + size + 1
    return [parse_migration(name, _BLOB_CACHE[blob]) for blob, name in entries]


def chain_problems(migrations: list) -> list:
    """Problems that stop the files being one linked list from 0000000000."""
    problems = [f"{m.name}: {m.error}" for m in migrations if m.error]
    good = [m for m in migrations if not m.error]
    for attr, what in (("revision", "revision"), ("down_revision", "down_revision")):
        seen = {}
        for m in good:
            seen.setdefault(getattr(m, attr), []).append(m.name)
        for value, names in sorted(seen.items()):
            if len(names) > 1:
                problems.append(f"{len(names)} migrations have {what} {value}: {', '.join(sorted(names))}")
    by_parent = {}
    for m in good:
        by_parent.setdefault(m.down_revision, m)
    current, reached = ROOT_PARENT, set()
    while current in by_parent and by_parent[current].name not in reached:
        reached.add(by_parent[current].name)
        current = by_parent[current].revision
    unreachable = sorted(m.name for m in good if m.name not in reached)
    if unreachable:
        problems.append(f"not reachable from {ROOT_PARENT}: {', '.join(unreachable)}")
    return problems


def chain_head(migrations: list) -> str:
    by_parent = {m.down_revision: m for m in migrations if not m.error}
    current = ROOT_PARENT
    while current in by_parent:
        current = by_parent[current].revision
    return current


def chain_order(migrations: list) -> list:
    """The migrations of a valid chain, from 0000000000 onwards."""
    by_parent = {m.down_revision: m for m in migrations if not m.error}
    ordered, current = [], ROOT_PARENT
    while current in by_parent and len(ordered) <= len(migrations):
        ordered.append(by_parent[current])
        current = by_parent[current].revision
    return ordered


def identity(m: Migration) -> str:
    """The file's content with its own two numbers blanked: the same before and after renumbering."""
    if not m.revision:
        return m.source
    return _replace_quoted(m.source, {m.revision: "@@REVISION@@", m.down_revision: "@@DOWN_REVISION@@"})


def merged_changes(merged: list, current: list) -> tuple:
    """(problems, notes) for a PR against the merged migrations."""
    by_name = {m.name: m for m in current}
    added_ids = {identity(m): m.name for m in current if m.name not in {o.name for o in merged}}
    problems, notes = [], []
    for old in merged:
        new = by_name.get(old.name)
        if new is None:
            if identity(old) in added_ids:
                problems.append(f"{old.name} is already on main and was renamed to {added_ids[identity(old)]}; "
                                "merged migrations keep their names")
            else:
                notes.append(f"{old.name} is backed out by this PR; at merge the bot drops it if it never "
                             "reached uat/prod2, otherwise keeps it and adds a migration that undoes it")
        elif new.source != old.source:
            problems.append(f"{old.name} is already on main and was changed; write a new migration instead")
    return problems, notes


def _replace_quoted(source: str, mapping: dict) -> str:
    # Two passes through placeholders, so 474->475 and 473->474 don't chain.
    for i, old in enumerate(mapping):
        source = re.sub(rf"(['\"]){old}\1", rf"\g<1>@@ALE1811_{i}@@\g<1>", source)
    for i, new in enumerate(mapping.values()):
        source = source.replace(f"@@ALE1811_{i}@@", new)
    return source


def renumber_source(source: str, old: Migration, revision: str, down_revision: str) -> str:
    """Point revision/down_revision (and any quoted copy of them) at the new numbers."""
    return _replace_quoted(source, {old.revision: revision, old.down_revision: down_revision})


def undo_source(original: Migration, revision: str, down_revision: str) -> str:
    """A migration that undoes `original` (runs its downgrade going up, its upgrade going down)."""
    return UNDO_TEMPLATE.format(name=original.name, revision=revision, down_revision=down_revision)


UNDO_TEMPLATE = '''"""Undo {name}: it was backed out of main after it was deployed.

Added by the migration renumber bot (ALE-1811). Databases that ran the
original get its downgrade here; a fresh database runs the original and then
this, so both end with the same schema.
"""
import importlib.util
from pathlib import Path

revision = "{revision}"
down_revision = "{down_revision}"
ORIGINAL = "{name}"


class _WithoutVersion:
    """The migration object, except that version updates are left to this file."""

    def __init__(self, migration):
        self._migration = migration

    def update_version_table(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return getattr(self._migration, name)


def _original():
    path = Path(__file__).with_name(ORIGINAL)
    spec = importlib.util.spec_from_file_location("undo_of_" + ORIGINAL[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def upgrade(migration):
    _original().downgrade(_WithoutVersion(migration))
    migration.update_version_table(version=revision)


def downgrade(migration):
    _original().upgrade(_WithoutVersion(migration))
    migration.update_version_table(version=down_revision)
'''


@dataclass
class Plan:
    deletes: list = field(default_factory=list)   # file names to remove
    writes: list = field(default_factory=list)    # (file name, source)
    renamed: list = field(default_factory=list)   # (old name, new name)
    reverted: list = field(default_factory=list)  # (name, "dropped" | "undone", undo file name or "")
    warnings: list = field(default_factory=list)

    def __bool__(self):
        return bool(self.deletes or self.writes)


def _next(head: str) -> str:
    return f"{int(head) + 1:010d}"


def plan_repair(start: list, current: list, order: dict = None, deployed: list = (),
                allow_revert: bool = True) -> Plan:
    """What makes `current` one valid chain again, given that `start` was the last valid one.

    `order` maps a file name to a sort key (the merge it arrived in); new
    files are numbered in that order, then by their own revision.
    `deployed` is the chain on the deployed branches (uat/prod2), as
    Migrations in order: those keep their names and come first, so a
    hotfix that reached a deployed branch before main keeps its number and
    main's undeployed migrations move after it.

    Reverts (files in `start` missing from `current`): a deployed one is put
    back and undone by a new migration at the end; an undeployed one is
    dropped.
    """
    if chain_problems(start):
        raise MigrationError("the starting chain is not valid")
    by_name = {m.name: m for m in current}
    start_chain = chain_order(start)
    # An edited merged migration got past the PR check (an admin override, like
    # the ALE-1635 fix to 372): keep it where it is, use the edited version, warn.
    edited = sorted(m.name for m in start_chain if m.name in by_name and by_name[m.name].source != m.source)
    start_chain = [by_name[m.name] if m.name in edited else m for m in start_chain]
    deployed = list(deployed)
    deployed_by_name = {m.name: m for m in deployed}
    # A deployed migration edited on main afterwards (e.g. made to work on a fresh
    # database) keeps its name and place; the edit itself is the author's call.
    changed = sorted(m.name for m in current if m.name in deployed_by_name
                     and deployed_by_name[m.name].source != m.source)

    # A start file that is here under another name was renumbered already
    # (by the bot, or a bot commit was reverted): it is the same migration.
    start_names = {m.name for m in start}
    by_identity = {(m.suffix, identity(m)): m for m in current if m.name not in start_names and m.revision}
    for i, m in enumerate(start_chain):
        if m.name not in by_name:
            moved = by_identity.pop((m.suffix, identity(m)), None)
            if moved:
                start_chain[i] = moved
    in_chain = {m.name for m in start_chain}
    gone = [m for m in start_chain if m.name not in by_name]
    if gone and not allow_revert:
        raise Backout(f"migrations on the base are missing here: {', '.join(m.name for m in gone)}; "
                      "merge the base into this branch first")
    new = [m for m in current if m.name not in in_chain]
    broken = [f"{m.name}: {m.error}" for m in new if m.error and not m.revision]
    if broken:
        raise MigrationError("cannot renumber malformed migrations: " + "; ".join(broken))
    order = order or {}
    new.sort(key=lambda m: (order.get(m.name, 0), int(m.revision), m.name))

    plan = Plan()
    if edited:
        plan.warnings.append(f"merged migrations were edited (kept in place; databases that already ran "
                             f"them do not see the edit): {', '.join(edited)}")
    if changed:
        plan.warnings.append(f"differ from the deployed copies (left as they are): {', '.join(changed)}")
    items = []  # ("migration", Migration) or ("undo", Migration it undoes)
    for m in start_chain:
        if m in gone:
            if m.name in deployed_by_name:
                plan.writes.append((m.name, m.source))  # databases ran it: keep it
                items.append(("migration", m))
            else:
                plan.reverted.append((m.name, "dropped", ""))
            continue
        items.append(("migration", m))
    items += [("undo", m) for m in reversed(gone) if m.name in deployed_by_name]
    items += [("migration", m) for m in new]

    # Deployed migrations first, under their own names, in their order.
    present = {m.name for kind, m in items if kind == "migration"}
    pinned = []
    for m in deployed:
        if m.name not in present:
            plan.warnings.append(
                f"{m.name} is on a deployed branch but not on main: merge that hotfix into main; "
                "until then promoting main to uat/prod2 fails its migration check")
            break
        pinned.append(m.name)
    first = {name: i for i, name in enumerate(pinned)}
    items.sort(key=lambda item: (0, first[item[1].name]) if item[0] == "migration" and item[1].name in first
               else (1, 0))  # stable: everything else keeps its order

    head = ROOT_PARENT
    for kind, m in items:
        if kind == "undo":
            revision = _next(head)
            name = f"{revision}_{head}_revert_{m.suffix}.py"
            plan.writes.append((name, undo_source(m, revision, head)))
            plan.reverted.append((m.name, "undone", name))
            head = revision
        elif m.name in first or (m.down_revision == head and not m.error):
            head = m.revision  # already in place
        else:
            head = _renumber_into(plan, m, head)
    return plan


def _renumber_into(plan: Plan, m: Migration, head: str) -> str:
    revision = _next(head)
    new_name = f"{revision}_{head}_{m.suffix}.py"
    new_source = renumber_source(m.source, m, revision, head)
    if new_name != m.name or new_source != m.source:
        if m.name not in [name for name, _ in plan.writes]:
            plan.deletes.append(m.name)
        else:  # it was being restored: restore it under the new name instead
            plan.writes = [(name, source) for name, source in plan.writes if name != m.name]
        plan.writes.append((new_name, new_source))
        if new_name != m.name:
            plan.renamed.append((m.name, new_name))
    return revision


def plan_renumber(good: list, current: list, order: dict = None) -> list:
    """[(old name, new name)] for the PR check's notes."""
    return plan_repair(good, current, order).renamed


def apply_plan(plan: Plan, directory: Path) -> None:
    for name in plan.deletes:
        (Path(directory) / name).unlink(missing_ok=True)
    for name, source in plan.writes:
        (Path(directory) / name).write_bytes(source.encode("utf-8"))


def last_valid_commit(repo: Path, ref: str = "HEAD", max_depth: int = 200) -> str:
    """Newest first-parent ancestor of ref (ref included) whose chain is valid."""
    commits = git(repo, "rev-list", "--first-parent", f"--max-count={max_depth}", ref).stdout.split()
    for commit in commits:
        if not chain_problems(load_ref(repo, commit)):
            return commit
    raise MigrationError(f"no valid migration chain in the last {max_depth} commits of {ref}")


def history(repo: Path, start: str, ref: str) -> tuple:
    """For first-parent commits start..ref: (name -> index it arrived at, name -> commit it
    arrived in, name -> commit it left in)."""
    commits = git(repo, "rev-list", "--first-parent", "--reverse", f"{start}..{ref}").stdout.split()
    index, arrived_in, left_in = {}, {}, {}
    previous = set(list_ref(repo, start))
    for i, commit in enumerate(commits):
        names = set(list_ref(repo, commit))
        for name in names - previous:
            index.setdefault(name, i)
            arrived_in.setdefault(name, commit)
        for name in previous - names:
            left_in.setdefault(name, commit)
        previous = names
    return index, arrived_in, left_in


def arrival_order(repo: Path, good: str, ref: str) -> tuple:
    index, arrived_in, _ = history(repo, good, ref)
    return index, arrived_in


def _ref_exists(repo: Path, ref: str) -> bool:
    return git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False).returncode == 0


DEPLOYED_WARNINGS = []


def deployed_chain(repo: Path, branches=DEPLOYED_BRANCHES) -> list:
    """The migrations on the deployed branches, in chain order (the longest of them).

    Every deployed branch's chain must be a prefix of the longest one;
    otherwise uat and prod2 ran different migrations under the same number
    and a person has to reconcile them.
    """
    chains = []
    for branch in branches:
        for ref in (f"origin/{branch}", branch):
            if _ref_exists(repo, ref):
                migrations = load_ref(repo, ref)
                problems = chain_problems(migrations)
                if problems:
                    # Not a branch anything deploys from in this state (e.g. abandoned):
                    # ignore it rather than block every merge.
                    warning = f"ignoring deployed branch {branch}: its migration chain is broken ({problems[0][:120]})"
                    if warning not in DEPLOYED_WARNINGS:
                        DEPLOYED_WARNINGS.append(warning)
                    break
                chains.append((branch, chain_order(migrations)))
                break
    if not chains:
        return []
    chains.sort(key=lambda c: len(c[1]), reverse=True)
    longest_branch, longest = chains[0]
    for branch, chain in chains[1:]:
        for a, b in zip(chain, longest):
            if a.name != b.name or a.source != b.source:
                raise MigrationError(f"{branch} has {a.name} where {longest_branch} has {b.name}: "
                                     "the deployed branches disagree, a person has to reconcile them")
    return longest


def deployed_names(repo: Path, branches=DEPLOYED_BRANCHES) -> set:
    return {m.name for m in deployed_chain(repo, branches)}


def _added_in(repo: Path, ref: str, name: str) -> str:
    """The first-parent commit that put `name` on `ref` (a file merged before
    the start that moved now, e.g. after a hotfix merged back): its PR gets told."""
    out = git(repo, "log", "-1", "--first-parent", "--diff-filter=A", "--format=%H", ref, "--",
              f"{MIGRATIONS_PATH}/{name}", check=False)
    return out.stdout.strip()


def repair(repo: Path, ref: str = "HEAD", commit: bool = False, base: str = None, since: str = None,
           deployed_branches=DEPLOYED_BRANCHES) -> dict:
    """Make the working tree's migrations one valid chain again. Returns a dict.

    The start is the newest valid first-parent commit of: `since` (the bot:
    the last commit it checked; CI on a PR: the PR's base), else `ref`.
    Migrations gone since the start were reverted; migrations added since are
    numbered after the chain in the order their merges landed. With `base` (a
    developer's branch: `--base origin/main`) the start is `base` and files
    only on the branch go last; nothing may be missing.
    """
    repo = Path(repo)
    directory = repo / MIGRATIONS_PATH
    current = load_directory(directory)
    result = {"status": "ok", "renamed": [], "reverted": [], "warnings": [], "detail": ""}
    try:
        deployed = deployed_chain(repo, deployed_branches)
        if not base and not since and not chain_problems(current) and not deployed:
            return result
        tip = base or since or ref
        start = last_valid_commit(repo, tip)
        if base:
            order, arrived_in, left_in = history(repo, start, base)
            last = len(order) + 1
            order = {m.name: order.get(m.name, last) for m in current}
        else:
            order, arrived_in, left_in = history(repo, start, ref)
        plan = plan_repair(load_ref(repo, start), current, order, deployed=deployed, allow_revert=not base)
    except Backout as exc:
        return dict(result, status="backout", detail=str(exc))
    except MigrationError as exc:
        return dict(result, status="invalid", detail=str(exc))
    snapshot = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file() and _is_migration_file(p.name)}
    apply_plan(plan, directory)
    problems = chain_problems(load_directory(directory))
    if problems:
        for p in directory.iterdir():
            if p.is_file() and _is_migration_file(p.name):
                p.unlink()
        for name, data in snapshot.items():
            (directory / name).write_bytes(data)
        return dict(result, status="invalid", detail="\n".join(problems))
    revert_commit = left_in.get(plan.reverted[0][0], "") if plan.reverted else ""
    result["renamed"] = [[old, new, arrived_in.get(old) or revert_commit or arrived_in.get(new)
                          or _added_in(repo, ref, old)]
                         for old, new in plan.renamed]
    result["reverted"] = [[name, how, undo, left_in.get(name, "")] for name, how, undo in plan.reverted]
    result["warnings"] = DEPLOYED_WARNINGS + plan.warnings
    if plan:
        result["status"] = "renumbered"
        if commit:
            git(repo, "add", "-A", MIGRATIONS_PATH)
            lines = [f"{old} -> {new}" for old, new, _ in result["renamed"]]
            lines += [f"{name} backed out: " + ("dropped" if how == "dropped" else f"undone by {undo}")
                      for name, how, undo, _ in result["reverted"]]
            git(repo, "commit", "-q", "-m", COMMIT_MESSAGE, "-m", "\n".join(lines))
    return result


def repair_and_push(repo: Path, branch: str = "main", attempts: int = 5,
                    deployed_branches=DEPLOYED_BRANCHES) -> dict:
    """Repair the tip of origin/<branch>, push, and move the bot's tag; retry if main moved meanwhile."""
    result = {"status": "push_rejected", "renamed": [], "reverted": [], "warnings": [], "detail": ""}
    tag = f"refs/tags/{STATE_TAG}"
    for _ in range(attempts):
        git(repo, "fetch", "-q", "origin", branch)
        git(repo, "fetch", "-q", "--force", "origin", f"+{tag}:{tag}", check=False)
        for deployed in deployed_branches:
            git(repo, "fetch", "-q", "origin", f"+refs/heads/{deployed}:refs/remotes/origin/{deployed}", check=False)
        git(repo, "checkout", "-q", "-B", branch, f"origin/{branch}")
        since = None
        if _ref_exists(repo, tag) and git(repo, "merge-base", "--is-ancestor", tag, "HEAD", check=False).returncode == 0:
            since = tag
        result = repair(repo, "HEAD", commit=True, since=since, deployed_branches=deployed_branches)
        if result["status"] not in ("ok", "renumbered"):
            return result
        refspecs = [f"+HEAD:{tag}"]
        if result["status"] == "renumbered":
            refspecs.insert(0, f"HEAD:refs/heads/{branch}")
        pushed = git(repo, "push", "-q", "--atomic", "origin", *refspecs, check=False)
        if pushed.returncode == 0:
            return result
        result = dict(result, status="push_rejected", detail=pushed.stderr.strip()[-1500:])
    return result


def revert_commits(repo: Path, commits: list) -> str:
    """Commit one revert of the given commits (a merge commit, a squash commit, or every
    commit of a rebase-merged PR) on the current branch; returns the new commit.

    The reverted migrations are found by content (numbers ignored), so this works
    when the bot renamed them after the merge. Conflicts outside migrations stop it.
    """
    repo = Path(repo)
    commits = [git(repo, "rev-parse", "--verify", f"{c}^{{commit}}").stdout.strip() for c in commits]
    commits = git(repo, "rev-list", "--no-walk", "--topo-order", *commits).stdout.split()  # newest first
    wanted, subjects = set(), []
    for commit in commits:
        parents = git(repo, "rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
        subjects.append(git(repo, "log", "-1", "--format=%s", commit).stdout.strip())
        added = git(repo, "diff", "--name-only", "--diff-filter=A", f"{commit}^1", commit,
                    "--", MIGRATIONS_PATH).stdout.split()
        for path in added:
            m = parse_migration(Path(path).name, git(repo, "show", f"{commit}:{path}").stdout)
            wanted.add((m.suffix, identity(m)))
        mainline = ["-m", "1"] if len(parents) > 1 else []
        git(repo, "revert", "--no-commit", *mainline, commit, check=False)
        conflicted = git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
        others = [path for path in conflicted if not path.startswith(MIGRATIONS_PATH + "/")]
        if others:
            git(repo, "revert", "--abort", check=False)
            git(repo, "reset", "-q", "--hard", "HEAD", check=False)
            raise MigrationError("the revert conflicts outside migrations, resolve by hand: " + ", ".join(others))
        for path in conflicted:
            git(repo, "rm", "-q", "--force", "--ignore-unmatch", path)
        git(repo, "revert", "--quit", check=False)
    for m in load_directory(repo / MIGRATIONS_PATH):
        if (m.suffix, identity(m)) in wanted:
            git(repo, "rm", "-q", "--force", f"{MIGRATIONS_PATH}/{m.name}")
    title = f'Revert "{subjects[-1]}"' if len(commits) == 1 else f"Revert {len(commits)} commits: {subjects[-1]}"
    git(repo, "commit", "-q", "--no-verify", "-m", title,
        "-m", "\n".join(f"This reverts commit {c}." for c in commits))
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def revert_merge(repo: Path, merge: str) -> str:
    return revert_commits(repo, [merge])


def check(repo: Path, base: str = None, strict: bool = False) -> int:
    current = load_directory(Path(repo) / MIGRATIONS_PATH)
    problems, notes = [], []
    if strict:
        problems = chain_problems(current)
    if base:
        merged = load_ref(repo, base)
        merged_names = {m.name for m in merged}
        added = [m for m in current if m.name not in merged_names]
        problems += [f"{m.name}: {m.error}" for m in added if m.error]
        problems += [
            f"{m.name}: name it {m.name[:22]}<ticket>_migration.py (e.g. {m.name[:22]}ale_1811_migration.py) "
            "so two PRs never add the same file name (GitHub would block the merge with a conflict)"
            for m in added if not m.error and m.suffix == "migration"
        ]
        changed, more_notes = merged_changes(merged, current)
        problems += changed
        notes += more_notes
        if not strict and not problems:
            if chain_problems(merged):
                notes.append("main is waiting for the renumber bot; numbers will be assigned at merge")
            else:
                try:
                    deployed = deployed_chain(Path(repo))
                except MigrationError as exc:
                    notes.append(f"deployed branches: {exc}")
                    deployed = []
                try:
                    plan = plan_repair(merged, current, deployed=deployed)
                except MigrationError as exc:
                    problems.append(str(exc))
                else:
                    notes += [f"{old} will become {new} when this PR merges" for old, new in plan.renamed]
                    notes += [f"{undo} will be added to undo {name}" for name, how, undo in plan.reverted if undo]
                    notes += plan.warnings
    if problems:
        print("[migrations] Migration files need fixing:", file=sys.stderr)
        for problem in problems:
            print(f"[migrations]   - {problem}", file=sys.stderr)
        return 1
    for note in notes:
        print(f"[migrations] Note: {note} (automatic, nothing to do).")
    print("[migrations] OK")
    return 0


def check_deployed(repo: Path, main_ref: str = "origin/main", branches=DEPLOYED_BRANCHES) -> int:
    """After a push to a deployed branch: is every deployed migration also on main?"""
    try:
        deployed = deployed_chain(repo, branches)
    except MigrationError as exc:
        print(f"[migrations] {exc}", file=sys.stderr)
        return 1
    on_main = {m.name: m for m in load_ref(repo, main_ref)}
    missing = [m.name for m in deployed if m.name not in on_main]
    differ = [m.name for m in deployed if m.name in on_main and on_main[m.name].source != m.source]
    for warning in DEPLOYED_WARNINGS:
        print(f"[migrations] Note: {warning}")
    if differ:
        print(f"[migrations] Note: edited on main after deploy (fine if intended): {', '.join(differ)}")
    if missing:
        print("[migrations] Deployed migrations that are not on main (merge the hotfix into main; the bot "
              "then puts main's own migrations after it): " + ", ".join(missing), file=sys.stderr)
        return 1
    print("[migrations] OK: every deployed migration is on main")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check")
    c.add_argument("--base", help="already-merged commit (the PR's base)")
    c.add_argument("--strict", action="store_true")
    r = sub.add_parser("repair")
    r.add_argument("--commit", action="store_true")
    r.add_argument("--push", action="store_true", help="repair origin/<branch>, commit, push, move the bot's tag")
    r.add_argument("--branch", default="main")
    r.add_argument("--base", help="put this branch's new migrations after REF (e.g. origin/main)")
    r.add_argument("--since", help="last commit known good (CI on a PR: HEAD^1), to see reverts")
    v = sub.add_parser("revert", help="revert merged PR commits (merge, squash or all rebased commits)")
    v.add_argument("commits", nargs="+")
    d = sub.add_parser("check-deployed")
    d.add_argument("--main", default="origin/main")
    for p in (c, r, v, d):
        p.add_argument("--repo", type=Path, default=None)
    args = parser.parse_args(argv)
    repo = args.repo or Path(git(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip())
    try:
        if args.command == "check":
            return check(repo, args.base, args.strict)
        if args.command == "check-deployed":
            return check_deployed(repo, args.main)
        if args.command == "revert":
            print(revert_commits(repo, args.commits))
            return 0
        if args.push:
            result = repair_and_push(repo, args.branch)
        else:
            result = repair(repo, commit=args.commit, base=args.base, since=args.since)
        print(json.dumps(result))
        return 0
    except MigrationError as exc:
        print(f"[migrations] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

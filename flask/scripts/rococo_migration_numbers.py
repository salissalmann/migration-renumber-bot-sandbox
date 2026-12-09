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

A migration that was on main and is gone (a PR was backed out) is not
repaired automatically: databases may already have run it. `repair` stops
with status "backout" so a person decides.

Standard library only.
"""
import argparse
import ast
import json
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
    pass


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


def merged_changes(merged: list, current: list) -> list:
    by_name = {m.name: m for m in current}
    problems = []
    for old in merged:
        new = by_name.get(old.name)
        if new is None:
            problems.append(f"{old.name} is already on main and was deleted or renamed")
        elif new.source != old.source:
            problems.append(f"{old.name} is already on main and was changed; write a new migration instead")
    return problems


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


def plan_renumber(good: list, current: list, order: dict = None) -> list:
    """[(migration, new name, new source)] that make `current` follow the valid chain `good`.

    `order` maps a file name to a sort key (the merge it arrived in); files
    are renumbered in that order, then by their own revision.
    """
    if chain_problems(good):
        raise MigrationError("the starting chain is not valid")
    current_by_name = {m.name: m for m in current}
    gone = sorted(m.name for m in good if m.name not in current_by_name)
    if gone:
        raise Backout(
            f"migrations that were on main are gone: {', '.join(gone)}. Backing out a merged migration "
            "needs a person: databases may already have run it"
        )
    edited = sorted(m.name for m in good if current_by_name[m.name].source != m.source)
    if edited:
        raise MigrationError(f"migrations already on main were edited: {', '.join(edited)}")
    good_names = {m.name for m in good}
    new = [m for m in current if m.name not in good_names]
    broken = [f"{m.name}: {m.error}" for m in new if m.error and not m.revision]
    if broken:
        raise MigrationError("cannot renumber malformed migrations: " + "; ".join(broken))
    order = order or {}
    new.sort(key=lambda m: (order.get(m.name, 0), int(m.revision), m.name))

    head = chain_head(good)
    plan = []
    for m in new:
        revision, down_revision = f"{int(head) + 1:010d}", head
        new_name = f"{revision}_{down_revision}_{m.suffix}.py"
        new_source = renumber_source(m.source, m, revision, down_revision)
        if new_name != m.name or new_source != m.source:
            plan.append((m, new_name, new_source))
        head = revision
    return plan


def apply_plan(plan: list, directory: Path) -> None:
    for m, _, _ in plan:
        (Path(directory) / m.name).unlink()
    for _, new_name, new_source in plan:
        (Path(directory) / new_name).write_bytes(new_source.encode("utf-8"))


def last_valid_commit(repo: Path, ref: str = "HEAD", max_depth: int = 200) -> str:
    """Newest first-parent ancestor of ref (ref included) whose chain is valid."""
    commits = git(repo, "rev-list", "--first-parent", f"--max-count={max_depth}", ref).stdout.split()
    for commit in commits:
        if not chain_problems(load_ref(repo, commit)):
            return commit
    raise MigrationError(f"no valid migration chain in the last {max_depth} commits of {ref}")


def arrival_order(repo: Path, good: str, ref: str) -> tuple:
    """(name -> index of the first-parent commit that added it, name -> that commit)."""
    commits = git(repo, "rev-list", "--first-parent", "--reverse", f"{good}..{ref}").stdout.split()
    index, arrived_in = {}, {}
    for i, commit in enumerate(commits):
        for name in list_ref(repo, commit):
            if name not in index:
                index[name], arrived_in[name] = i, commit
    return index, arrived_in


def repair(repo: Path, ref: str = "HEAD", commit: bool = False, base: str = None) -> dict:
    """Renumber the working tree's new migrations so the chain is valid again.

    Without `base` (the bot, and CI on a PR merge commit) the start is the
    newest valid first-parent commit of `ref`, and files added after it keep
    the order their merges landed in. With `base` (a developer's branch:
    `--base origin/main`) the start is the newest valid commit of `base`;
    files only on the branch go after everything already on `base`.
    """
    repo = Path(repo)
    directory = repo / MIGRATIONS_PATH
    current = load_directory(directory)
    if not chain_problems(current):
        return {"status": "ok", "renamed": [], "detail": ""}
    tip = base or ref
    good = last_valid_commit(repo, tip)
    order, arrived_in = arrival_order(repo, good, tip)
    if base:
        last = len(order) + 1
        order = {m.name: order.get(m.name, last) for m in current}
    try:
        plan = plan_renumber(load_ref(repo, good), current, order)
    except Backout as exc:
        return {"status": "backout", "renamed": [], "detail": str(exc)}
    except MigrationError as exc:
        return {"status": "invalid", "renamed": [], "detail": str(exc)}
    apply_plan(plan, directory)
    problems = chain_problems(load_directory(directory))
    if problems:
        for m, new_name, _ in plan:
            (directory / new_name).unlink(missing_ok=True)
        for m, _, _ in plan:
            (directory / m.name).write_bytes(m.source.encode("utf-8"))
        return {"status": "invalid", "renamed": [], "detail": "\n".join(problems)}
    renamed = [[m.name, new_name, arrived_in.get(m.name, "")] for m, new_name, _ in plan]
    if commit and plan:
        git(repo, "add", "-A", MIGRATIONS_PATH)
        body = "\n".join(f"{old} -> {new}" for old, new, _ in renamed)
        git(repo, "commit", "-q", "-m", COMMIT_MESSAGE, "-m", body)
    return {"status": "renumbered" if plan else "ok", "renamed": renamed, "detail": ""}


def repair_and_push(repo: Path, branch: str = "main", attempts: int = 5) -> dict:
    """Repair the tip of origin/<branch> and push; retry if another merge lands meanwhile."""
    result = {"status": "push_rejected", "renamed": [], "detail": ""}
    for _ in range(attempts):
        git(repo, "fetch", "-q", "origin", branch)
        git(repo, "checkout", "-q", "-B", branch, f"origin/{branch}")
        result = repair(repo, "HEAD", commit=True)
        if result["status"] != "renumbered":
            return result
        pushed = git(repo, "push", "-q", "origin", f"HEAD:refs/heads/{branch}", check=False)
        if pushed.returncode == 0:
            return result
        result = {"status": "push_rejected", "renamed": result["renamed"], "detail": pushed.stderr.strip()[-1500:]}
    return result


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
        problems += merged_changes(merged, current)
        if not strict and not problems and chain_problems(current):
            if chain_problems(merged):
                notes = ["main is waiting for the renumber bot; numbers will be assigned at merge"]
                plan = []
            else:
                try:
                    plan = plan_renumber(merged, current)
                except MigrationError as exc:
                    problems.append(str(exc))
                    plan = []
            notes += [f"{m.name} will become {new} when this PR merges" for m, new, _ in plan]
    if problems:
        print("[migrations] Migration files need fixing:", file=sys.stderr)
        for problem in problems:
            print(f"[migrations]   - {problem}", file=sys.stderr)
        return 1
    for note in notes:
        print(f"[migrations] Note: {note} (automatic, nothing to do).")
    print("[migrations] OK")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check")
    c.add_argument("--base", help="already-merged commit (the PR's base)")
    c.add_argument("--strict", action="store_true")
    r = sub.add_parser("repair")
    r.add_argument("--commit", action="store_true")
    r.add_argument("--push", action="store_true", help="repair origin/<branch>, commit and push")
    r.add_argument("--branch", default="main")
    r.add_argument("--base", help="put this branch's new migrations after REF (e.g. origin/main)")
    for p in (c, r):
        p.add_argument("--repo", type=Path, default=None)
    args = parser.parse_args(argv)
    repo = args.repo or Path(git(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip())
    try:
        if args.command == "check":
            return check(repo, args.base, args.strict)
        result = repair_and_push(repo, args.branch) if args.push else repair(repo, commit=args.commit, base=args.base)
        print(json.dumps(result))
        return 0
    except MigrationError as exc:
        print(f"[migrations] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

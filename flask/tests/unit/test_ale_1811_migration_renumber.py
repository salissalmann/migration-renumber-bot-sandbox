"""ALE-1811: migration numbers are assigned when a PR merges.

Every test builds real git repositories: a bare "GitHub" remote, developer
clones that open PR branches, a "DevOps" clone that merges them with
`git merge --no-ff` (what the Merge button does) and a bot clone that runs
`rococo_migration_numbers.py repair --push` the way the workflow does.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


def _script_path() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        for candidate in (parent / "scripts" / "rococo_migration_numbers.py",
                          parent / "flask" / "scripts" / "rococo_migration_numbers.py"):
            if candidate.is_file():
                return candidate
    raise RuntimeError("rococo_migration_numbers.py not found")


SCRIPT = _script_path()
_spec = importlib.util.spec_from_file_location("rococo_migration_numbers", SCRIPT)
numbers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(numbers)

MIGRATIONS = numbers.MIGRATIONS_PATH
_GIT_HOME = tempfile.TemporaryDirectory()


def setUpModule():
    config = Path(_GIT_HOME.name) / "gitconfig"
    config.write_text(
        "[user]\n\tname = Test\n\temail = test@example.invalid\n"
        "[init]\n\tdefaultBranch = main\n[commit]\n\tgpgsign = false\n"
        "[advice]\n\tdetachedHead = false\n"
    )
    os.environ.update({"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"})


def tearDownModule():
    _GIT_HOME.cleanup()


def n(value: int) -> str:
    return f"{value:010d}"


def migration_source(rev: int, down: int, note: str = "", extra: str = "") -> str:
    return textwrap.dedent(f'''\
        """{note or f"migration {rev}"}"""

        revision = "{n(rev)}"
        down_revision = "{n(down)}"
        @@EXTRA@@

        def upgrade(migration):
            migration.execute("CREATE TABLE IF NOT EXISTS t_{rev} (id int)")
            migration.update_version_table(version=revision)


        def downgrade(migration):
            migration.execute("DROP TABLE IF EXISTS t_{rev}")
            migration.update_version_table(version=down_revision)
        ''').replace("@@EXTRA@@", extra)


def fname(rev: int, down: int) -> str:
    return f"{n(rev)}_{n(down)}_migration.py"


def run(cwd, *args, check=True) -> subprocess.CompletedProcess:
    result = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and result.returncode != 0:
        raise AssertionError(f"{args} failed in {cwd}:\n{result.stdout}\n{result.stderr}")
    return result


class Sandbox:
    """A remote with main at migrations 1, 2, 5 (5 follows 2, like 431_427 on main) and 6."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.origin = tmp / "origin.git"
        run(tmp, "git", "init", "-q", "--bare", str(self.origin))
        seed = self.clone("seed")
        for rev, down in ((1, 0), (2, 1), (5, 2), (6, 5)):
            self.write(seed, fname(rev, down), migration_source(rev, down))
        # Like 0000000361 on main: a byte-order mark at the start.
        bom = seed / MIGRATIONS / fname(2, 1)
        bom.write_bytes(b"\xef\xbb\xbf" + bom.read_bytes())
        (seed / MIGRATIONS / "__init__.py").write_text("")
        run(seed, "git", "add", "-A")
        run(seed, "git", "commit", "-q", "-m", "seed")
        run(seed, "git", "push", "-q", "origin", "HEAD:main")
        self.devops = self.clone("devops")
        self.bot_repo = self.clone("bot")

    def clone(self, name: str) -> Path:
        path = self.tmp / name
        run(self.tmp, "git", "clone", "-q", str(self.origin), str(path))
        return path

    @staticmethod
    def write(repo: Path, name: str, source: str) -> None:
        path = repo / MIGRATIONS / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def open_pr(self, branch: str, files: dict, base: str = "origin/main", repo: Path = None) -> Path:
        """Commit `files` on a new branch made from `base` and push it."""
        repo = repo or (self.tmp / f"dev-{branch}")
        if not repo.exists():
            repo = self.clone(f"dev-{branch}")
        run(repo, "git", "fetch", "-q", "origin")
        run(repo, "git", "checkout", "-q", "-B", branch, base)
        for name, source in files.items():
            self.write(repo, name, source)
        run(repo, "git", "add", "-A")
        run(repo, "git", "commit", "-q", "-m", f"{branch}: add migrations")
        run(repo, "git", "push", "-q", "-f", "origin", f"{branch}:{branch}")
        return repo

    def merge(self, branch: str, method: str = "merge") -> str:
        """What GitHub's merge button does: "merge" (--no-ff), "squash" or "rebase"."""
        run(self.devops, "git", "fetch", "-q", "origin")
        run(self.devops, "git", "checkout", "-q", "-B", "main", "origin/main")
        if method == "merge":
            run(self.devops, "git", "merge", "-q", "--no-ff", "-m", f"Merge pull request from {branch}", f"origin/{branch}")
        elif method == "squash":
            run(self.devops, "git", "merge", "-q", "--squash", f"origin/{branch}")
            run(self.devops, "git", "commit", "-q", "-m", f"{branch} (squashed)")
        elif method == "rebase":
            run(self.devops, "git", "checkout", "-q", "-B", "rebase-tmp", f"origin/{branch}")
            run(self.devops, "git", "rebase", "-q", "origin/main")
            run(self.devops, "git", "checkout", "-q", "main")
            run(self.devops, "git", "merge", "-q", "--ff-only", "rebase-tmp")
        run(self.devops, "git", "push", "-q", "origin", "main")
        return run(self.devops, "git", "rev-parse", "HEAD").stdout.strip()

    def open_pr_commits(self, branch: str, commits: list, base: str = "origin/main") -> Path:
        """A PR with one commit per dict of files (for rebase merges)."""
        repo = self.tmp / f"dev-{branch}"
        if not repo.exists():
            repo = self.clone(f"dev-{branch}")
        run(repo, "git", "fetch", "-q", "origin")
        run(repo, "git", "checkout", "-q", "-B", branch, base)
        for i, files in enumerate(commits):
            for name, source in files.items():
                path = repo / name if "/" in name else repo / MIGRATIONS / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source)
            run(repo, "git", "add", "-A")
            run(repo, "git", "commit", "-q", "-m", f"{branch}: commit {i + 1}")
        run(repo, "git", "push", "-q", "-f", "origin", f"{branch}:{branch}")
        return repo

    def push_branch(self, branch: str, ref: str = "origin/main") -> None:
        run(self.devops, "git", "fetch", "-q", "origin")
        run(self.devops, "git", "push", "-q", "-f", "origin", f"{ref}:refs/heads/{branch}")

    def bot(self, repo: Path = None) -> dict:
        """The workflow step: repair origin/main and push."""
        out = run(repo or self.bot_repo, sys.executable, str(SCRIPT), "repair", "--push")
        return json.loads(out.stdout.strip().splitlines()[-1])

    def promote_to_uat(self) -> None:
        """A deploy: uat (a deployed branch) gets main as it is now."""
        run(self.devops, "git", "fetch", "-q", "origin")
        run(self.devops, "git", "push", "-q", "-f", "origin", "origin/main:refs/heads/uat")

    def revert(self, merge: str, tool: bool = False) -> str:
        """DevOps backs a PR out: GitHub's Revert (git revert -m 1) or the script's `revert`."""
        run(self.devops, "git", "fetch", "-q", "origin")
        run(self.devops, "git", "checkout", "-q", "-B", "main", "origin/main")
        if tool:
            run(self.devops, sys.executable, str(SCRIPT), "revert", merge)
        else:
            run(self.devops, "git", "revert", "--no-edit", "-m", "1", merge)
        run(self.devops, "git", "push", "-q", "origin", "main")
        return self.main_sha()

    def main_files(self) -> list:
        return numbers.list_ref(self.origin, "main")

    def main_source(self, name: str) -> str:
        return run(self.origin, "git", "show", f"main:{MIGRATIONS}/{name}").stdout

    def main_sha(self) -> str:
        return run(self.origin, "git", "rev-parse", "main").stdout.strip()

    def branch_sha(self, branch: str) -> str:
        return run(self.origin, "git", "rev-parse", branch).stdout.strip()

    def main_chain_problems(self) -> list:
        return numbers.chain_problems(numbers.load_ref(self.origin, "main"))

    def check(self, repo: Path, *args) -> subprocess.CompletedProcess:
        return run(repo, sys.executable, str(SCRIPT), "check", *args, check=False)


SEED = [fname(1, 0), fname(2, 1), fname(5, 2), fname(6, 5)]


class RenumberAtMergeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sb = Sandbox(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    # --- the everyday cases -------------------------------------------------

    def test_seed_main_is_valid_and_bot_does_nothing(self):
        before = self.sb.main_sha()
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(self.sb.bot()["status"], "ok")
        self.assertEqual(self.sb.main_sha(), before)

    def test_two_prs_same_numbers_different_names(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_add_a.py": migration_source(7, 6, "A")})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_add_b.py": migration_source(7, 6, "B")})
        self.sb.merge("pr-a")
        self.assertEqual(self.sb.bot()["status"], "ok")
        b_before = self.sb.branch_sha("pr-b")

        merge_b = self.sb.merge("pr-b")
        self.assertTrue(self.sb.main_chain_problems())  # broken until the bot runs
        result = self.sb.bot()

        self.assertEqual(result["status"], "renumbered")
        self.assertEqual(result["renamed"], [[f"{n(7)}_{n(6)}_add_b.py", f"{n(8)}_{n(7)}_add_b.py", merge_b]])
        files = self.sb.main_files()
        self.assertIn(f"{n(7)}_{n(6)}_add_a.py", files)  # A keeps its number
        self.assertIn(f"{n(8)}_{n(7)}_add_b.py", files)
        src = self.sb.main_source(f"{n(8)}_{n(7)}_add_b.py")
        self.assertIn(f'revision = "{n(8)}"', src)
        self.assertIn(f'down_revision = "{n(7)}"', src)
        self.assertIn('"""B"""', src)
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(self.sb.branch_sha("pr-b"), b_before)  # the PR branch itself is not rewritten

    def test_same_file_name_in_two_prs_is_a_git_conflict_not_a_silent_skip(self):
        self.sb.open_pr("pr-a", {fname(7, 6): migration_source(7, 6, "A")})
        self.sb.open_pr("pr-b", {fname(7, 6): migration_source(7, 6, "B")})
        self.sb.merge("pr-a")
        with self.assertRaises(AssertionError):
            self.sb.merge("pr-b")  # GitHub would show "This branch has conflicts"
        run(self.sb.devops, "git", "merge", "--abort")
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_only_the_merged_pr_is_renumbered_other_open_prs_untouched(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.open_pr("pr-c", {f"{n(7)}_{n(6)}_c.py": migration_source(7, 6)})
        open_before = {b: self.sb.branch_sha(b) for b in ("pr-b", "pr-c")}
        self.sb.merge("pr-a")
        self.sb.bot()
        self.sb.merge("pr-b")
        self.sb.bot()
        self.assertEqual(self.sb.branch_sha("pr-c"), open_before["pr-c"])
        self.assertEqual(self.sb.branch_sha("pr-b"), open_before["pr-b"])
        self.assertNotIn(f"{n(7)}_{n(6)}_c.py", self.sb.main_files())
        # C gets its turn when it merges.
        self.sb.merge("pr-c")
        self.assertEqual(self.sb.bot()["renamed"][0][1], f"{n(9)}_{n(8)}_c.py")
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_pr_with_two_migrations_keeps_its_own_order(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {
            f"{n(7)}_{n(6)}_b1.py": migration_source(7, 6, "first"),
            f"{n(8)}_{n(7)}_b2.py": migration_source(8, 7, "second"),
        })
        self.sb.merge("pr-a")
        self.sb.merge("pr-b")
        result = self.sb.bot()
        self.assertEqual([r[1] for r in result["renamed"]], [f"{n(8)}_{n(7)}_b1.py", f"{n(9)}_{n(8)}_b2.py"])
        self.assertIn('"""first"""', self.sb.main_source(f"{n(8)}_{n(7)}_b1.py"))
        self.assertIn('"""second"""', self.sb.main_source(f"{n(9)}_{n(8)}_b2.py"))
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_stale_branch_made_long_ago_is_renumbered_onto_the_tip(self):
        old_base = self.sb.main_sha()
        for i, name in enumerate(("x", "y", "z")):
            self.sb.open_pr(f"pr-{name}", {f"{n(7 + i)}_{n(6 + i)}_{name}.py": migration_source(7 + i, 6 + i)})
            self.sb.merge(f"pr-{name}")
            self.assertEqual(self.sb.bot()["status"], "ok")
        # Written when main ended at 6, like a 471_470 PR while main is at 473.
        self.sb.open_pr("pr-old", {f"{n(7)}_{n(6)}_old.py": migration_source(7, 6)}, base=old_base)
        self.sb.merge("pr-old")
        result = self.sb.bot()
        self.assertEqual(result["renamed"][0][1], f"{n(10)}_{n(9)}_old.py")
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_pr_with_a_gap_is_closed_up(self):
        self.sb.open_pr("pr-gap", {f"{n(20)}_{n(19)}_gap.py": migration_source(20, 19)})
        self.sb.merge("pr-gap")
        self.assertEqual(self.sb.bot()["renamed"][0][1], f"{n(7)}_{n(6)}_gap.py")

    def test_several_merges_before_the_bot_runs_are_numbered_in_merge_order(self):
        # Bot runs were lost/cancelled: three merges land, then one bot run.
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(9)}_{n(8)}_b.py": migration_source(9, 8)})  # bigger number, merged 2nd
        self.sb.open_pr("pr-c", {f"{n(7)}_{n(6)}_c.py": migration_source(7, 6)})  # smaller number, merged 3rd
        self.sb.merge("pr-a")
        merge_b = self.sb.merge("pr-b")
        merge_c = self.sb.merge("pr-c")
        result = self.sb.bot()
        self.assertEqual(result["renamed"], [
            [f"{n(9)}_{n(8)}_b.py", f"{n(8)}_{n(7)}_b.py", merge_b],
            [f"{n(7)}_{n(6)}_c.py", f"{n(9)}_{n(8)}_c.py", merge_c],
        ])
        self.assertIn(f"{n(7)}_{n(6)}_a.py", self.sb.main_files())
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_bot_run_is_idempotent_and_its_own_push_is_a_no_op(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-a")
        self.sb.merge("pr-b")
        self.assertEqual(self.sb.bot()["status"], "renumbered")
        after = self.sb.main_sha()
        log = run(self.sb.origin, "git", "log", "-1", "--format=%s%n%b", "main").stdout
        self.assertIn(numbers.COMMIT_MESSAGE, log)
        self.assertIn(f"{n(7)}_{n(6)}_b.py -> {n(8)}_{n(7)}_b.py", log)
        # The bot's own push re-triggers the workflow: nothing to do.
        self.assertEqual(self.sb.bot()["status"], "ok")
        self.assertEqual(self.sb.main_sha(), after)

    def test_pr_already_numbered_correctly_makes_no_bot_commit(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.merge("pr-a")
        merged = self.sb.main_sha()
        self.assertEqual(self.sb.bot()["status"], "ok")
        self.assertEqual(self.sb.main_sha(), merged)

    def test_pr_without_migrations_is_ignored(self):
        repo = self.sb.clone("dev-docs")
        run(repo, "git", "checkout", "-q", "-b", "pr-docs")
        (repo / "README.md").write_text("docs")
        run(repo, "git", "add", "-A")
        run(repo, "git", "commit", "-q", "-m", "docs")
        run(repo, "git", "push", "-q", "origin", "pr-docs")
        self.sb.merge("pr-docs")
        self.assertEqual(self.sb.bot()["status"], "ok")

    def test_quoted_copies_of_the_numbers_are_rewritten_and_nothing_else(self):
        extra = 'PREVIOUS = "%s"\nUNRELATED = "0000000099"\n# mentions 0000000007 in a comment' % n(6)
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6, extra=extra).replace(
            "version=revision", f'version="{n(7)}"')})
        self.sb.merge("pr-a")
        self.sb.merge("pr-b")
        self.assertEqual(self.sb.bot()["status"], "renumbered")
        src = self.sb.main_source(f"{n(8)}_{n(7)}_b.py")
        self.assertIn(f'update_version_table(version="{n(8)}")', src)
        self.assertIn(f'PREVIOUS = "{n(7)}"', src)
        self.assertIn('UNRELATED = "0000000099"', src)
        self.assertIn("# mentions 0000000007 in a comment", src)  # unquoted: left alone

    def test_push_rejected_because_another_merge_landed_is_retried(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.open_pr("pr-c", {f"{n(7)}_{n(6)}_c.py": migration_source(7, 6)})
        self.sb.merge("pr-a")
        self.sb.merge("pr-b")
        # While the bot is working, DevOps merges C: the bot's first push is
        # rejected. A pre-push hook does the merge at exactly that moment.
        hook = self.sb.bot_repo / ".git" / "hooks" / "pre-push"
        marker = self.sb.tmp / "hook-ran"
        hook.write_text(textwrap.dedent(f"""\
            #!/bin/sh
            if [ ! -f "{marker}" ]; then
              touch "{marker}"
              cd "{self.sb.devops}" && git fetch -q origin && git checkout -q -B main origin/main \\
                && git merge -q --no-ff -m "Merge pr-c" origin/pr-c && git push -q origin main
            fi
            exit 0
            """))
        hook.chmod(0o755)
        result = self.sb.bot()
        self.assertTrue(marker.exists())
        self.assertEqual(result["status"], "renumbered")
        self.assertEqual([r[1] for r in result["renamed"]], [f"{n(8)}_{n(7)}_b.py", f"{n(9)}_{n(8)}_c.py"])
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_two_bots_racing_end_with_one_valid_chain(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-a")
        self.sb.merge("pr-b")
        second_bot = self.sb.clone("bot2")
        first = self.sb.bot()
        second = self.sb.bot(second_bot)  # started from a stale clone; fetches first
        self.assertEqual(first["status"], "renumbered")
        self.assertEqual(second["status"], "ok")
        self.assertEqual(self.sb.main_chain_problems(), [])

    # --- what the bot refuses to do ----------------------------------------

    # --- reverts -----------------------------------------------------------

    def _merge_a_then_b(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        merge_a = self.sb.merge("pr-a")
        self.assertEqual(self.sb.bot()["status"], "ok")
        self.sb.open_pr("pr-b", {f"{n(8)}_{n(7)}_b.py": migration_source(8, 7)})
        merge_b = self.sb.merge("pr-b")
        self.assertEqual(self.sb.bot()["status"], "ok")
        return merge_a, merge_b

    def test_revert_of_a_middle_migration_never_deployed_is_dropped_and_the_gap_closed(self):
        merge_a, _ = self._merge_a_then_b()
        revert = self.sb.revert(merge_a)
        self.assertTrue(self.sb.main_chain_problems())
        result = self.sb.bot()
        self.assertEqual(result["status"], "renumbered")
        self.assertEqual(result["reverted"], [[f"{n(7)}_{n(6)}_a.py", "dropped", "", revert]])
        self.assertEqual(result["renamed"], [[f"{n(8)}_{n(7)}_b.py", f"{n(7)}_{n(6)}_b.py", revert]])
        self.assertEqual(self.sb.main_files(), SEED + [f"{n(7)}_{n(6)}_b.py"])
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(self.sb.bot()["status"], "ok")

    def test_revert_of_a_middle_migration_already_deployed_is_undone_by_a_new_migration(self):
        merge_a, _ = self._merge_a_then_b()
        self.sb.promote_to_uat()  # databases ran 7 and 8
        self.sb.revert(merge_a)
        result = self.sb.bot()
        undo = f"{n(9)}_{n(8)}_revert_a.py"
        self.assertEqual(result["reverted"][0][:3], [f"{n(7)}_{n(6)}_a.py", "undone", undo])
        self.assertEqual(result["renamed"], [])
        self.assertEqual(self.sb.main_files(), SEED + [f"{n(7)}_{n(6)}_a.py", f"{n(8)}_{n(7)}_b.py", undo])
        src = self.sb.main_source(undo)
        self.assertIn(f'ORIGINAL = "{n(7)}_{n(6)}_a.py"', src)
        self.assertIn(f'revision = "{n(9)}"', src)
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_revert_of_the_newest_migration_never_deployed_is_recorded(self):
        _, merge_b = self._merge_a_then_b()
        revert = self.sb.revert(merge_b)
        self.assertEqual(self.sb.main_chain_problems(), [])  # looks fine without the bot's tag
        result = self.sb.bot()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["reverted"], [[f"{n(8)}_{n(7)}_b.py", "dropped", "", revert]])
        self.assertNotIn(f"{n(8)}_{n(7)}_b.py", self.sb.main_files())

    def test_revert_of_the_newest_migration_already_deployed_is_undone(self):
        _, merge_b = self._merge_a_then_b()
        self.sb.promote_to_uat()
        self.sb.revert(merge_b)
        result = self.sb.bot()
        self.assertEqual(result["status"], "renumbered")
        self.assertEqual(result["reverted"][0][:3], [f"{n(8)}_{n(7)}_b.py", "undone", f"{n(9)}_{n(8)}_revert_b.py"])
        self.assertIn(f"{n(8)}_{n(7)}_b.py", self.sb.main_files())

    def test_revert_of_two_deployed_migrations_undoes_newest_first(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a1.py": migration_source(7, 6),
                                 f"{n(8)}_{n(7)}_a2.py": migration_source(8, 7)})
        merge_a = self.sb.merge("pr-a")
        self.sb.bot()
        self.sb.promote_to_uat()
        self.sb.revert(merge_a)
        result = self.sb.bot()
        self.assertEqual([r[:3] for r in result["reverted"]], [
            [f"{n(8)}_{n(7)}_a2.py", "undone", f"{n(9)}_{n(8)}_revert_a2.py"],
            [f"{n(7)}_{n(6)}_a1.py", "undone", f"{n(10)}_{n(9)}_revert_a1.py"],
        ])

    def test_revert_of_a_pr_the_bot_renamed(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-a")
        self.sb.bot()
        merge_b = self.sb.merge("pr-b")
        self.sb.bot()  # b is now 8_7
        with self.assertRaises(AssertionError):
            self.sb.revert(merge_b)  # GitHub's Revert button: modify/delete conflict
        run(self.sb.devops, "git", "revert", "--abort", check=False)
        self.sb.revert(merge_b, tool=True)
        self.assertNotIn(f"{n(8)}_{n(7)}_b.py", self.sb.main_files())
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(self.sb.bot()["reverted"][0][:2], [f"{n(8)}_{n(7)}_b.py", "dropped"])

    def test_revert_in_the_same_batch_as_new_merges(self):
        merge_a, _ = self._merge_a_then_b()
        self.sb.open_pr("pr-c", {f"{n(9)}_{n(8)}_c.py": migration_source(9, 8)})
        self.sb.revert(merge_a)
        self.sb.merge("pr-c")  # no bot run in between
        result = self.sb.bot()
        self.assertEqual(self.sb.main_files(), SEED + [f"{n(7)}_{n(6)}_b.py", f"{n(8)}_{n(7)}_c.py"])
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(result["reverted"][0][1], "dropped")

    def test_restoring_a_dropped_migration_brings_it_back_at_the_end(self):
        merge_a, _ = self._merge_a_then_b()
        revert = self.sb.revert(merge_a)
        self.sb.bot()
        self.sb.revert(revert)  # revert the revert: a's file comes back as 7_6 next to b's 7_6
        self.sb.bot()
        self.assertEqual(self.sb.main_files(), SEED + [f"{n(7)}_{n(6)}_b.py", f"{n(8)}_{n(7)}_a.py"])
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_ci_rechecking_the_bot_commit_changes_nothing(self):
        merge_a, _ = self._merge_a_then_b()
        self.sb.revert(merge_a)
        self.sb.bot()
        repo = self.sb.clone("ci")
        out = run(repo, sys.executable, str(SCRIPT), "repair", "--since", "HEAD^1")
        self.assertEqual(json.loads(out.stdout)["status"], "ok", out.stdout)
        self.assertEqual(run(repo, "git", "status", "--porcelain").stdout, "")

    def test_edited_merged_migration_is_kept_with_a_warning(self):
        # The PR check blocks this; if an admin merges it anyway the bot must not jam.
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {
            f"{n(7)}_{n(6)}_b.py": migration_source(7, 6),
            fname(6, 5): migration_source(6, 5, "edited"),
        })
        self.sb.merge("pr-a")
        self.sb.bot()
        self.sb.merge("pr-b")
        result = self.sb.bot()
        self.assertEqual(result["status"], "renumbered")
        self.assertTrue(any(fname(6, 5) in w for w in result["warnings"]), result)
        self.assertIn('"""edited"""', self.sb.main_source(fname(6, 5)))
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(self.sb.bot()["status"], "ok")  # and the next run is clean

    def test_malformed_new_migration_is_refused(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": "revision = None\n"})
        self.sb.merge("pr-a")
        result = self.sb.bot()
        self.assertEqual(result["status"], "invalid")
        self.assertIn("revision", result["detail"])

    def test_file_name_and_content_disagree_is_fixed_from_the_content(self):
        # Name says 7_6 but the file says 9_8: rococo reads the name, the
        # version table gets the content. Renumbering rewrites both.
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(9, 8)})
        self.sb.merge("pr-a")
        result = self.sb.bot()
        self.assertEqual(result["status"], "renumbered")
        src = self.sb.main_source(f"{n(7)}_{n(6)}_a.py")
        self.assertIn(f'revision = "{n(7)}"', src)
        self.assertIn(f'down_revision = "{n(6)}"', src)


class MoreScenarioTests(unittest.TestCase):
    """Squash/rebase merges, bot-commit reverts, lost tag, force-push, hotfixes on deployed branches."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sb = Sandbox(Path(self._tmp.name))
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.merge("pr-a")
        self.sb.bot()

    def tearDown(self):
        self._tmp.cleanup()

    def files_after_seed(self):
        return [f for f in self.sb.main_files() if f not in SEED]

    def test_squash_merge_clash_is_renumbered(self):
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6), "app/code_b.py": "B = 1\n"})
        squash = self.sb.merge("pr-b", "squash")
        result = self.sb.bot()
        self.assertEqual(result["renamed"], [[f"{n(7)}_{n(6)}_b.py", f"{n(8)}_{n(7)}_b.py", squash]])
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_rebase_merge_of_two_commits_is_renumbered_in_order(self):
        self.sb.open_pr_commits("pr-b", [{f"{n(7)}_{n(6)}_b1.py": migration_source(7, 6)},
                                         {f"{n(8)}_{n(7)}_b2.py": migration_source(8, 7)}])
        self.sb.merge("pr-b", "rebase")
        result = self.sb.bot()
        self.assertEqual([r[1] for r in result["renamed"]], [f"{n(8)}_{n(7)}_b1.py", f"{n(9)}_{n(8)}_b2.py"])
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_revert_of_a_squash_merged_pr_reverts_code_and_migrations(self):
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        repo = self.sb.tmp / "dev-pr-b"
        (repo / "app").mkdir(exist_ok=True)
        (repo / "app" / "code_b.py").write_text("B = 1\n")
        run(repo, "git", "add", "-A")
        run(repo, "git", "commit", "-q", "-m", "code")
        run(repo, "git", "push", "-q", "-f", "origin", "pr-b:pr-b")
        squash = self.sb.merge("pr-b", "squash")
        self.sb.bot()  # b becomes 8_7
        self.sb.revert(squash, tool=True)
        tree = run(self.sb.origin, "git", "ls-tree", "-r", "--name-only", "main").stdout
        self.assertNotIn("app/code_b.py", tree)  # the code is reverted too
        self.assertNotIn(f"{n(8)}_{n(7)}_b.py", self.sb.main_files())
        self.assertEqual(self.sb.bot()["reverted"][0][:2], [f"{n(8)}_{n(7)}_b.py", "dropped"])

    def test_revert_of_a_rebase_merged_pr_with_two_commits(self):
        self.sb.open_pr_commits("pr-b", [{f"{n(7)}_{n(6)}_b1.py": migration_source(7, 6)},
                                         {f"{n(8)}_{n(7)}_b2.py": migration_source(8, 7), "app/code_b.py": "B\n"}])
        before = run(self.sb.origin, "git", "rev-parse", "main").stdout.strip()
        self.sb.merge("pr-b", "rebase")
        commits = run(self.sb.origin, "git", "rev-list", f"{before}..main").stdout.split()
        self.sb.bot()
        run(self.sb.devops, "git", "fetch", "-q", "origin")
        run(self.sb.devops, "git", "checkout", "-q", "-B", "main", "origin/main")
        run(self.sb.devops, sys.executable, str(SCRIPT), "revert", *commits)
        run(self.sb.devops, "git", "push", "-q", "origin", "main")
        self.assertEqual(self.files_after_seed(), [f"{n(7)}_{n(6)}_a.py"])
        self.assertNotIn("app/code_b.py", run(self.sb.origin, "git", "ls-tree", "-r", "--name-only", "main").stdout)
        self.assertEqual(sorted(r[1] for r in self.sb.bot()["reverted"]), ["dropped", "dropped"])

    def test_someone_reverts_the_bot_commit_and_the_bot_fixes_it_again(self):
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-b")
        self.sb.bot()
        bot_commit = self.sb.main_sha()
        run(self.sb.devops, "git", "fetch", "-q", "origin")
        run(self.sb.devops, "git", "checkout", "-q", "-B", "main", "origin/main")
        run(self.sb.devops, "git", "revert", "--no-edit", bot_commit)
        run(self.sb.devops, "git", "push", "-q", "origin", "main")
        self.assertTrue(self.sb.main_chain_problems())
        result = self.sb.bot()
        self.assertEqual(result["reverted"], [])
        self.assertEqual(self.files_after_seed(), [f"{n(7)}_{n(6)}_a.py", f"{n(8)}_{n(7)}_b.py"])
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_bot_tag_deleted_still_works(self):
        run(self.sb.origin, "git", "tag", "-d", numbers.STATE_TAG)
        run(self.sb.bot_repo, "git", "tag", "-d", numbers.STATE_TAG, check=False)
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-b")
        self.assertEqual(self.sb.bot()["status"], "renumbered")
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(run(self.sb.origin, "git", "rev-parse", numbers.STATE_TAG).stdout.strip(), self.sb.main_sha())

    def test_main_force_pushed_back_past_the_tag(self):
        self.sb.open_pr("pr-b", {f"{n(8)}_{n(7)}_b.py": migration_source(8, 7)})
        self.sb.merge("pr-b")
        self.sb.bot()
        run(self.sb.devops, "git", "push", "-q", "-f", "origin", "origin/main~2:refs/heads/main")
        self.assertEqual(self.sb.bot()["status"], "ok")  # tag is not on main any more: start over
        self.sb.open_pr("pr-c", {f"{n(7)}_{n(6)}_c.py": migration_source(7, 6)})
        self.sb.merge("pr-c")
        self.sb.bot()
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_hotfix_on_uat_keeps_its_number_when_merged_back_to_main(self):
        self.sb.promote_to_uat()  # uat ends at 7 (a)
        # main moves on: O takes 8, not deployed
        self.sb.open_pr("pr-o", {f"{n(8)}_{n(7)}_o.py": migration_source(8, 7)})
        merged_o = self.sb.merge("pr-o")
        self.sb.bot()
        # hotfix H goes straight to uat as 8
        hot = self.sb.open_pr("hotfix-h", {f"{n(8)}_{n(7)}_h.py": migration_source(8, 7)}, base="origin/uat")
        run(hot, "git", "push", "-q", "origin", "hotfix-h:uat")
        run(self.sb.bot_repo, "git", "fetch", "-q", "origin", "+refs/heads/uat:refs/remotes/origin/uat")
        out = run(self.sb.bot_repo, sys.executable, str(SCRIPT), "check-deployed", check=False)
        self.assertEqual(out.returncode, 1)
        self.assertIn(f"{n(8)}_{n(7)}_h.py", out.stderr)
        # a main merge meanwhile: bot works and warns
        self.sb.open_pr("pr-p", {f"{n(9)}_{n(8)}_p.py": migration_source(9, 8)})
        merged_p = self.sb.merge("pr-p")
        result = self.sb.bot()
        self.assertTrue(any("hotfix" in w for w in result["warnings"]), result)
        # promoting main to uat now would clash: the uat PR check refuses
        prom = self.sb.clone("promote")
        run(prom, "git", "checkout", "-q", "-B", "promote", "origin/uat")
        run(prom, "git", "merge", "-q", "--no-edit", "origin/main")
        self.assertNotEqual(self.sb.check(prom, "--strict").returncode, 0)
        # the hotfix comes back to main: H keeps 8 everywhere, main's own move after it
        back = self.sb.clone("back")
        run(back, "git", "checkout", "-q", "-B", "backmerge", "origin/main")
        run(back, "git", "merge", "-q", "--no-edit", "origin/uat")
        run(back, "git", "push", "-q", "origin", "backmerge")
        self.sb.merge("backmerge")
        result = self.sb.bot()
        self.assertEqual(self.files_after_seed(), [f"{n(7)}_{n(6)}_a.py", f"{n(8)}_{n(7)}_h.py",
                                                   f"{n(9)}_{n(8)}_o.py", f"{n(10)}_{n(9)}_p.py"])
        self.assertEqual(self.sb.main_chain_problems(), [])
        self.assertEqual(result["warnings"], [])
        # O and P merged before the bot's start: each move names the merge that added it, so its PR is told
        self.assertEqual(sorted(c for _, _, c in result["renamed"]), sorted([merged_o, merged_p]))

    def test_uat_and_prod2_disagree_stops_the_bot(self):
        self.sb.promote_to_uat()
        hot = self.sb.open_pr("hot-uat", {f"{n(8)}_{n(7)}_u.py": migration_source(8, 7)}, base="origin/uat")
        run(hot, "git", "push", "-q", "origin", "hot-uat:uat")
        hot2 = self.sb.open_pr("hot-prod", {f"{n(8)}_{n(7)}_p.py": migration_source(8, 7)}, base="origin/main")
        run(hot2, "git", "push", "-q", "-f", "origin", "hot-prod:prod2")
        self.sb.open_pr("pr-x", {f"{n(8)}_{n(7)}_x.py": migration_source(8, 7)})
        self.sb.merge("pr-x")
        result = self.sb.bot()
        self.assertEqual(result["status"], "invalid")
        self.assertIn("disagree", result["detail"])

    def test_broken_deployed_branch_is_ignored_with_a_warning(self):
        broken = self.sb.clone("broken")
        run(broken, "git", "checkout", "-q", "-B", "uat", "origin/main")
        run(broken, "git", "rm", "-q", f"{MIGRATIONS}/{fname(5, 2)}")
        run(broken, "git", "commit", "-q", "-m", "broken uat")
        run(broken, "git", "push", "-q", "-f", "origin", "uat")
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-b")
        result = self.sb.bot()
        self.assertEqual(result["status"], "renumbered")
        self.assertTrue(any("ignoring deployed branch uat" in w for w in result["warnings"]))

    def test_mixed_revert_undoes_the_deployed_and_drops_the_rest(self):
        self.sb.promote_to_uat()  # a (7) deployed
        self.sb.open_pr("pr-b", {f"{n(8)}_{n(7)}_b.py": migration_source(8, 7)})
        self.sb.merge("pr-b")
        self.sb.bot()  # b (8) not deployed
        run(self.sb.devops, "git", "fetch", "-q", "origin")
        run(self.sb.devops, "git", "checkout", "-q", "-B", "main", "origin/main")
        run(self.sb.devops, "git", "rm", "-q", f"{MIGRATIONS}/{n(7)}_{n(6)}_a.py", f"{MIGRATIONS}/{n(8)}_{n(7)}_b.py")
        run(self.sb.devops, "git", "commit", "-q", "-m", "back out a and b")
        run(self.sb.devops, "git", "push", "-q", "origin", "main")
        result = self.sb.bot()
        self.assertEqual(sorted(r[:3] for r in result["reverted"]), [
            [f"{n(7)}_{n(6)}_a.py", "undone", f"{n(8)}_{n(7)}_revert_a.py"],
            [f"{n(8)}_{n(7)}_b.py", "dropped", ""],
        ])
        self.assertEqual(self.files_after_seed(), [f"{n(7)}_{n(6)}_a.py", f"{n(8)}_{n(7)}_revert_a.py"])

    def test_deployed_migration_edited_on_main_is_left_alone_with_a_warning(self):
        self.sb.promote_to_uat()
        run(self.sb.devops, "git", "fetch", "-q", "origin")
        run(self.sb.devops, "git", "checkout", "-q", "-B", "main", "origin/main")
        path = self.sb.devops / MIGRATIONS / f"{n(7)}_{n(6)}_a.py"
        path.write_text(path.read_text() + "# fixed for fresh databases\n")
        run(self.sb.devops, "git", "commit", "-qam", "fix a")
        run(self.sb.devops, "git", "push", "-q", "origin", "main")
        self.sb.bot()  # tag moves (the edit happened outside the bot's view)
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-b")
        result = self.sb.bot()
        self.assertEqual(result["renamed"][0][1], f"{n(8)}_{n(7)}_b.py")
        self.assertTrue(any("differ from the deployed" in w for w in result["warnings"]))


class PullRequestCheckTests(unittest.TestCase):
    """The PR check is lenient: a clash is a note, not a failure."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sb = Sandbox(Path(self._tmp.name))
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.merge("pr-a")

    def tearDown(self):
        self._tmp.cleanup()

    def _pr_merge_ref(self, branch: str, files: dict) -> Path:
        """What actions/checkout gives a pull_request run: main merged with the PR."""
        repo = self.sb.open_pr(branch, files, base="origin/main~1")
        run(repo, "git", "checkout", "-q", "--detach", "origin/main")
        run(repo, "git", "merge", "-q", "--no-ff", "-m", "merge ref", branch)
        return repo

    def test_clash_with_main_passes_with_a_note(self):
        repo = self._pr_merge_ref("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        result = self.sb.check(repo, "--base", "HEAD^1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"will become {n(8)}_{n(7)}_b.py", result.stdout)
        self.assertNotEqual(self.sb.check(repo, "--strict").returncode, 0)

    def test_editing_a_merged_migration_fails(self):
        repo = self._pr_merge_ref("pr-b", {fname(5, 2): migration_source(5, 2, "edited")})
        result = self.sb.check(repo, "--base", "HEAD^1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("already on main and was changed", result.stderr)

    def test_renaming_a_merged_migration_fails(self):
        repo = self.sb.clone("dev-ren")
        run(repo, "git", "checkout", "-q", "-b", "pr-ren")
        run(repo, "git", "mv", f"{MIGRATIONS}/{fname(5, 2)}", f"{MIGRATIONS}/{n(5)}_{n(2)}_renamed.py")
        result = self.sb.check(repo, "--base", "origin/main")
        self.assertEqual(result.returncode, 1)
        self.assertIn("was renamed", result.stderr)

    def test_deleting_a_merged_migration_is_a_revert_and_passes_with_a_note(self):
        repo = self.sb.clone("dev-del")
        run(repo, "git", "checkout", "-q", "-b", "pr-del")
        run(repo, "git", "rm", "-q", f"{MIGRATIONS}/{fname(5, 2)}")
        result = self.sb.check(repo, "--base", "origin/main")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("is backed out by this PR", result.stdout)

    def test_new_file_without_a_ticket_in_its_name_fails(self):
        repo = self._pr_merge_ref("pr-b", {fname(8, 7): migration_source(8, 7)})
        result = self.sb.check(repo, "--base", "HEAD^1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("<ticket>_migration.py", result.stderr)

    def test_old_files_named_migration_py_are_fine(self):
        repo = self._pr_merge_ref("pr-b", {f"{n(8)}_{n(7)}_ale_1_migration.py": migration_source(8, 7)})
        self.assertEqual(self.sb.check(repo, "--base", "HEAD^1").returncode, 0)

    def test_malformed_migration_fails(self):
        repo = self._pr_merge_ref("pr-b", {f"{n(8)}_{n(7)}_b_migration.py": "revision = '8'\ndown_revision = '7'\n"})
        result = self.sb.check(repo, "--base", "HEAD^1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("10-digit", result.stderr)

    def test_check_while_main_waits_for_the_bot_does_not_fail_prs(self):
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.sb.merge("pr-b")  # main is broken until the bot runs
        repo = self._pr_merge_ref("pr-c", {f"{n(7)}_{n(6)}_c.py": migration_source(7, 6)})
        result = self.sb.check(repo, "--base", "HEAD^1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("waiting for the renumber bot", result.stdout)

    def test_ci_simulates_the_numbers_the_pr_will_get(self):
        repo = self._pr_merge_ref("pr-b", {
            f"{n(7)}_{n(6)}_b1.py": migration_source(7, 6),
            f"{n(8)}_{n(7)}_b2.py": migration_source(8, 7),
        })
        out = run(repo, sys.executable, str(SCRIPT), "repair")
        result = json.loads(out.stdout)
        self.assertEqual(result["status"], "renumbered")
        self.assertEqual(numbers.chain_problems(numbers.load_directory(repo / MIGRATIONS)), [])
        self.assertTrue((repo / MIGRATIONS / f"{n(9)}_{n(8)}_b2.py").exists())
        # Simulation only: nothing committed.
        self.assertEqual(run(repo, "git", "log", "-1", "--format=%s").stdout.strip(), "merge ref")

    def test_developer_can_renumber_their_branch_onto_main(self):
        repo = self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)}, base="origin/main~1")
        run(repo, "git", "merge", "-q", "--no-edit", "origin/main")  # developer pulls main into the branch
        self.assertTrue(numbers.chain_problems(numbers.load_directory(repo / MIGRATIONS)))
        out = run(repo, sys.executable, str(SCRIPT), "repair", "--base", "origin/main")
        self.assertEqual(json.loads(out.stdout)["renamed"][0][:2], [f"{n(7)}_{n(6)}_b.py", f"{n(8)}_{n(7)}_b.py"])
        self.assertTrue((repo / MIGRATIONS / f"{n(7)}_{n(6)}_a.py").exists())  # main's file untouched


FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "api" and "/commits/" in sys.argv[2]:
    sha = sys.argv[2].split("/commits/")[1].split("/")[0]
    prs = json.load(open(os.environ["FAKE_GH_PRS"]))
    if sha in prs:
        print(prs[sha])
"""


class BotScriptTests(unittest.TestCase):
    """flask/scripts/migration_renumber_bot.sh, the workflow body, with a fake `gh`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sb = Sandbox(Path(self._tmp.name))
        self.bin = self.sb.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "gh").write_text(FAKE_GH)
        (self.bin / "gh").chmod(0o755)
        self.log = self.sb.tmp / "gh.log"
        self.prs_file = self.sb.tmp / "prs.json"
        self.prs = {}

    def tearDown(self):
        self._tmp.cleanup()

    def merge(self, branch: str, number: int) -> str:
        sha = self.sb.merge(branch)
        self.prs[sha] = number
        return sha

    def run_bot(self):
        self.prs_file.write_text(json.dumps(self.prs))
        env = dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", GITHUB_REPOSITORY="org/ale-backend",
                   FAKE_GH_LOG=str(self.log), FAKE_GH_PRS=str(self.prs_file), RUNNER_TEMP=str(self.sb.tmp))
        result = subprocess.run(["bash", str(SCRIPT.parent / "migration_renumber_bot.sh")], cwd=self.sb.bot_repo,
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        comments = {int(c[2]): c[c.index("--body") + 1] for c in calls if c[:2] == ["pr", "comment"]}
        return result, comments

    def test_clash_renumbers_and_comments_only_on_the_merged_pr(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        self.sb.open_pr("pr-b", {f"{n(7)}_{n(6)}_b.py": migration_source(7, 6)})
        self.merge("pr-a", 11)
        self.merge("pr-b", 12)
        result, comments = self.run_bot()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(list(comments), [12])
        self.assertIn(f"`{n(7)}_{n(6)}_b.py` → `{n(8)}_{n(7)}_b.py`", comments[12])
        self.assertIn("roll them back", comments[12])
        self.assertEqual(self.sb.main_chain_problems(), [])

    def test_valid_main_makes_no_comment(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        before = self.sb.main_sha()
        self.merge("pr-a", 11)
        result, comments = self.run_bot()
        self.assertEqual((result.returncode, comments), (0, {}), result.stdout)
        self.assertNotEqual(self.sb.main_sha(), before)  # the merge itself
        self.assertEqual(self.sb.bot()["status"], "ok")

    def test_lost_runs_comment_on_each_merged_pr_with_its_own_files(self):
        for name in ("a", "b", "c"):
            self.sb.open_pr(f"pr-{name}", {f"{n(7)}_{n(6)}_{name}.py": migration_source(7, 6)})
        self.merge("pr-a", 11)
        self.merge("pr-b", 12)
        self.merge("pr-c", 13)
        result, comments = self.run_bot()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(sorted(comments), [12, 13])
        self.assertIn(f"{n(8)}_{n(7)}_b.py", comments[12])
        self.assertNotIn("_c.py", comments[12])
        self.assertIn(f"{n(9)}_{n(8)}_c.py", comments[13])

    def test_revert_comments_on_the_revert_pr(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        merge_a = self.merge("pr-a", 11)
        self.sb.open_pr("pr-b", {f"{n(8)}_{n(7)}_b.py": migration_source(8, 7)})
        self.merge("pr-b", 12)
        self.run_bot()
        self.prs[self.sb.revert(merge_a)] = 14  # the revert PR
        result, comments = self.run_bot()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"`{n(7)}_{n(6)}_a.py` was backed out", comments[14])
        self.assertIn(f"`{n(8)}_{n(7)}_b.py` → `{n(7)}_{n(6)}_b.py`", comments[14])

    def test_deployed_revert_comment_names_the_undo_migration(self):
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6)})
        merge_a = self.merge("pr-a", 11)
        self.run_bot()
        self.sb.promote_to_uat()
        self.prs[self.sb.revert(merge_a)] = 15
        result, comments = self.run_bot()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"`{n(8)}_{n(7)}_revert_a.py` undoes it", comments[15])

    def test_warnings_are_printed_for_the_log(self):
        self.run_bot()
        self.sb.open_pr("pr-a", {f"{n(7)}_{n(6)}_a.py": migration_source(7, 6), fname(6, 5): "# edited\n" + migration_source(6, 5)})
        self.prs[self.sb.merge("pr-a")] = 16
        result, comments = self.run_bot()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("::warning::merged migrations were edited", result.stdout)


class HelperTests(unittest.TestCase):
    def test_swapped_numbers_do_not_chain(self):
        src = 'a = "0000000007"\nb = "0000000008"\n'
        out = numbers._replace_quoted(src, {"0000000007": "0000000008", "0000000008": "0000000009"})
        self.assertEqual(out, 'a = "0000000008"\nb = "0000000009"\n')

    def test_revision_must_be_greater_than_down_revision(self):
        # Found on the GitHub sandbox: a file with revision == down_revision
        # passed the PR check, then could not be renumbered.
        for rev, down in ((0, 0), (5, 5), (4, 6)):
            m = numbers.parse_migration(f"{n(rev)}_{n(down)}_x_migration.py", migration_source(rev, down))
            self.assertIn("must be greater", m.error)

    def test_bom_file_parses(self):
        m = numbers.parse_migration(fname(2, 1), "﻿" + migration_source(2, 1))
        self.assertEqual((m.revision, m.down_revision, m.error), (n(2), n(1), ""))

    def test_duplicate_parent_is_a_chain_problem(self):
        migs = [numbers.parse_migration(fname(1, 0), migration_source(1, 0)),
                numbers.parse_migration(f"{n(2)}_{n(1)}_a.py", migration_source(2, 1)),
                numbers.parse_migration(f"{n(3)}_{n(1)}_b.py", migration_source(3, 1))]
        problems = numbers.chain_problems(migs)
        self.assertTrue(any("down_revision 0000000001" in p for p in problems), problems)

    def test_real_main_chain_is_valid(self):
        directory = SCRIPT.parent.parent / "app" / "migrations"
        self.assertEqual(numbers.chain_problems(numbers.load_directory(directory)), [])


if __name__ == "__main__":
    unittest.main()

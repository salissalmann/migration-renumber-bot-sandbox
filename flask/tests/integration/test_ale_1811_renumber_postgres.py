"""ALE-1811 end to end: merge-time renumbering against real PostgreSQL + Rococo.

Each test builds git repositories the way GitHub works (see
tests/unit/test_ale_1811_migration_renumber.py: PR branches, DevOps merging
with --no-ff, the bot pushing its fix to main), then "deploys" commits of main
to real databases with scripts/run_migrations.py, which runs rococo-postgres.

Skipped unless ALE1811_PG_E2E=1 and POSTGRES_* point at a throwaway server
where this user may CREATE DATABASE (the fresh-db CI service, or a
`docker run postgres:17.2-bookworm` on your machine). It creates and drops
databases named ale1811_*.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

RUN = os.environ.get("ALE1811_PG_E2E") == "1"
FLASK_DIR = Path(__file__).resolve().parents[2]
WRAPPER = FLASK_DIR / "scripts" / "run_migrations.py"
DB_VERSION_SQL = FLASK_DIR.parent / "services" / "postgres" / "dbVersion.sql"

_spec = importlib.util.spec_from_file_location(
    "ale_1811_git_cases", FLASK_DIR / "tests" / "unit" / "test_ale_1811_migration_renumber.py")
cases = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cases)
n, Sandbox, MIGRATIONS, numbers = cases.n, cases.Sandbox, cases.MIGRATIONS, cases.numbers


def feature(rev: int, down: int, label: str, sleep: float = 0) -> str:
    """A migration that creates feature_<label> and logs every run in migration_runs."""
    pause = f'\n    migration.execute("SELECT pg_sleep({sleep})")' if sleep else ""
    return textwrap.dedent(f'''\
        revision = "{n(rev)}"
        down_revision = "{n(down)}"


        def upgrade(migration):
            migration.execute("CREATE TABLE IF NOT EXISTS migration_runs (label text, at timestamptz DEFAULT now())")
            migration.execute("INSERT INTO migration_runs (label) VALUES ('up:{label}')")@@PAUSE@@
            migration.execute("CREATE TABLE feature_{label} (id int)")
            migration.update_version_table(version=revision)


        def downgrade(migration):
            migration.execute("DROP TABLE feature_{label}")
            migration.execute("INSERT INTO migration_runs (label) VALUES ('down:{label}')")
            migration.update_version_table(version=down_revision)
        ''').replace("@@PAUSE@@", pause)


def name(rev: int, down: int, label: str) -> str:
    return f"{n(rev)}_{n(down)}_{label}_migration.py"


@unittest.skipUnless(RUN, "set ALE1811_PG_E2E=1 with POSTGRES_* pointing at a throwaway server")
class RenumberPostgresE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg2

        cls.psycopg2 = psycopg2
        cls.base_env = {k: os.environ[k] for k in
                        ("POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_PASSWORD")}
        cls.env = dict(os.environ)
        cls.env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{cls.env.get('PATH', '')}"
        cases.setUpModule()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.sb = Sandbox(self.tmp)
        self.dbs = []

    def tearDown(self):
        for db in self.dbs:
            self._admin(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        self._tmp.cleanup()

    # --- database helpers ---------------------------------------------------

    def _connect(self, db: str):
        return self.psycopg2.connect(
            host=self.base_env["POSTGRES_HOST"], port=self.base_env["POSTGRES_PORT"],
            user=self.base_env["POSTGRES_USER"], password=self.base_env["POSTGRES_PASSWORD"], dbname=db)

    def _admin(self, sql: str):
        conn = self._connect("postgres")
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.close()

    def create_db(self, label: str) -> str:
        db = f"ale1811_{label}_{os.getpid()}"
        self._admin(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        self._admin(f'CREATE DATABASE "{db}"')
        self.dbs.append(db)
        conn = self._connect(db)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(DB_VERSION_SQL.read_text())
        conn.close()
        return db

    def query(self, db: str, sql: str) -> list:
        conn = self._connect(db)
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                return cur.fetchall()
        finally:
            conn.close()

    def version(self, db: str) -> str:
        return self.query(db, "SELECT version FROM db_version")[0][0]

    def tables(self, db: str) -> set:
        return {r[0] for r in self.query(
            db, "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}

    def runs(self, db: str) -> list:
        if "migration_runs" not in self.tables(db):
            return []
        return [r[0] for r in self.query(db, "SELECT label FROM migration_runs ORDER BY at, label")]

    # --- "deploy" helpers ---------------------------------------------------

    def checkout(self, ref: str, label: str) -> Path:
        """The migrations folder of `ref` on the remote, as an image built from it would have."""
        target = self.tmp / f"build-{label}"
        if target.exists():
            subprocess.run(["rm", "-rf", str(target)], check=True)
        cases.run(self.tmp, "git", "clone", "-q", str(self.sb.origin), str(target))
        cases.run(target, "git", "checkout", "-q", ref)
        return target / MIGRATIONS

    def deploy(self, migrations_dir: Path, db: str) -> subprocess.CompletedProcess:
        """What docker-entrypoint.sh runs when a container starts."""
        env = dict(self.env, POSTGRES_DB=db)
        return subprocess.run([sys.executable, str(WRAPPER), "--migrations-dir", str(migrations_dir)],
                              cwd=self.tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def rococo(self, migrations_dir: Path, db: str, command: str) -> subprocess.CompletedProcess:
        env = dict(self.env, POSTGRES_DB=db)
        return subprocess.run(["rococo-postgres", "--migrations-dir", str(migrations_dir), command],
                              cwd=self.tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def assertDeployed(self, result, db, version):
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.version(db), n(version))

    # --- 1. the bug this fixes ---------------------------------------------

    def test_today_rococo_silently_skips_one_of_two_clashing_migrations(self):
        # Two PRs both wrote 7_6 and both merged: plain rococo exits 0 and
        # one migration never runs. The wrapper now refuses instead.
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        self.sb.open_pr("pr-b", {name(7, 6, "b"): feature(7, 6, "b")})
        self.sb.merge("pr-a")
        self.sb.merge("pr-b")
        broken = self.checkout("main", "broken")

        plain = self.create_db("plain")
        rf = self.rococo(broken, plain, "rf")
        self.assertEqual(rf.returncode, 0)
        self.assertEqual(self.version(plain), n(7))
        self.assertEqual(len({"feature_a", "feature_b"} & self.tables(plain)), 1, "one migration was skipped")

        guarded = self.create_db("guarded")
        result = self.deploy(broken, guarded)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("not one chain", result.stdout)
        self.assertEqual(self.version(guarded), n(0))  # nothing ran

    # --- 2. a day of merges, deployed after every merge --------------------

    def test_incremental_deploys_match_a_fresh_build(self):
        prod = self.create_db("prod")
        self.assertDeployed(self.deploy(self.checkout("main", "start"), prod), prod, 6)

        # Four PRs, all written against the same main (all chose 7_6), one
        # with two migrations, one branched long before.
        old_base = self.sb.main_sha()
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        self.sb.open_pr("pr-b", {name(7, 6, "b1"): feature(7, 6, "b1"), name(8, 7, "b2"): feature(8, 7, "b2")})
        self.sb.open_pr("pr-c", {name(7, 6, "c"): feature(7, 6, "c")}, base=old_base)
        self.sb.open_pr("pr-d", {name(30, 29, "d"): feature(30, 29, "d")})

        expected_version = 6
        for branch, added in (("pr-a", 1), ("pr-b", 2), ("pr-c", 1), ("pr-d", 1)):
            self.sb.merge(branch)
            # Main is broken for a moment; a deploy from it refuses and leaves prod alone.
            if self.sb.main_chain_problems():
                before = self.version(prod)
                refused = self.deploy(self.checkout("main", f"window-{branch}"), prod)
                self.assertEqual(refused.returncode, 1, refused.stdout)
                self.assertEqual(self.version(prod), before)
            self.assertIn(self.sb.bot()["status"], ("ok", "renumbered"))
            self.assertEqual(self.sb.main_chain_problems(), [])
            expected_version += added
            self.assertDeployed(self.deploy(self.checkout("main", branch), prod), prod, expected_version)

        fresh = self.create_db("fresh")
        self.assertDeployed(self.deploy(self.checkout("main", "final"), fresh), fresh, 11)
        features = {"feature_a", "feature_b1", "feature_b2", "feature_c", "feature_d"}
        self.assertTrue(features <= self.tables(prod))
        self.assertEqual(self.tables(prod), self.tables(fresh))
        self.assertEqual(sorted(self.runs(prod)), sorted(f"up:{f[8:]}" for f in features))  # each ran once
        self.assertEqual(self.runs(prod), self.runs(fresh))  # same order on both

    def test_lost_bot_runs_then_one_repair_deploys_in_merge_order(self):
        prod = self.create_db("prod")
        self.deploy(self.checkout("main", "start"), prod)
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        self.sb.open_pr("pr-b", {name(7, 6, "b"): feature(7, 6, "b")})
        self.sb.open_pr("pr-c", {name(7, 6, "c"): feature(7, 6, "c")})
        for branch in ("pr-a", "pr-b", "pr-c"):
            self.sb.merge(branch)
        self.assertEqual(self.sb.bot()["status"], "renumbered")
        self.assertDeployed(self.deploy(self.checkout("main", "fixed"), prod), prod, 9)
        self.assertEqual(self.runs(prod), ["up:a", "up:b", "up:c"])

    # --- 3. two containers starting together -------------------------------

    def test_two_containers_migrating_together_run_each_migration_once(self):
        self.sb.open_pr("pr-slow", {name(7, 6, "slow"): feature(7, 6, "slow", sleep=2)})
        self.sb.merge("pr-slow")
        build = self.checkout("main", "slow")
        db = self.create_db("nodes")
        env = dict(self.env, POSTGRES_DB=db)
        procs = [subprocess.Popen([sys.executable, str(WRAPPER), "--migrations-dir", str(build)], cwd=self.tmp,
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                 for _ in range(2)]
        outputs = [p.communicate(timeout=120)[0] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0], outputs)
        self.assertEqual(self.runs(db), ["up:slow"])
        self.assertTrue(any("waiting for it" in out for out in outputs), outputs)
        self.assertEqual(self.version(db), n(7))

    def test_without_the_lock_two_containers_collide(self):
        # Control for the test above: plain rococo, started together.
        self.sb.open_pr("pr-slow", {name(7, 6, "slow"): feature(7, 6, "slow", sleep=2)})
        self.sb.merge("pr-slow")
        build = self.checkout("main", "slow")
        db = self.create_db("nolock")
        self.assertEqual(self.rococo(build, db, "rf").returncode, 0)
        self.assertEqual(self.rococo(build, db, "rb").returncode, 0)  # back to 6, ready to race
        env = dict(self.env, POSTGRES_DB=db)
        procs = [subprocess.Popen(["rococo-postgres", "--migrations-dir", str(build), "rf"], cwd=self.tmp, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(2)]
        outputs = [p.communicate(timeout=120)[0] for p in procs]
        ups = [r for r in self.runs(db) if r == "up:slow"]
        # Once before the race, then both containers start it again; the
        # loser usually dies on the CREATE TABLE ("Halting.") and exits 0.
        self.assertGreaterEqual(len(ups), 3, (self.runs(db), outputs))
        self.assertTrue(any("Halting." in out for out in outputs), outputs)

    # --- 4. the developer's local database ----------------------------------

    def _developer_ran_b_then_a_merged_first(self):
        dev_repo = self.sb.open_pr("pr-b", {name(7, 6, "b"): feature(7, 6, "b")})
        local = self.create_db("local")
        self.assertDeployed(self.deploy(dev_repo / MIGRATIONS, local), local, 7)  # B ran locally as 7
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        self.sb.merge("pr-a")
        self.sb.bot()
        self.sb.merge("pr-b")
        self.assertEqual(self.sb.bot()["renamed"][0][1], name(8, 7, "b"))
        return dev_repo, local

    def test_pulling_main_without_rolling_back_breaks_the_local_database(self):
        dev_repo, local = self._developer_ran_b_then_a_merged_first()
        cases.run(dev_repo, "git", "checkout", "-q", "-B", "main", "origin/main")
        cases.run(dev_repo, "git", "pull", "-q", "origin", "main")
        result = self.deploy(dev_repo / MIGRATIONS, local)
        # DB said 7 (B). Main's 7 is A, so A never runs; rococo re-runs B as 8 and fails.
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertNotIn("feature_a", self.tables(local))

    def test_rolling_back_before_pulling_keeps_the_local_database_right(self):
        dev_repo, local = self._developer_ran_b_then_a_merged_first()
        # The documented step: roll back your own migrations while your branch is checked out.
        self.assertEqual(self.rococo(dev_repo / MIGRATIONS, local, "rb").returncode, 0)
        self.assertEqual(self.version(local), n(6))
        cases.run(dev_repo, "git", "fetch", "-q", "origin")
        cases.run(dev_repo, "git", "checkout", "-q", "-B", "main", "origin/main")
        self.assertDeployed(self.deploy(dev_repo / MIGRATIONS, local), local, 8)
        self.assertEqual(self.runs(local), ["up:b", "down:b", "up:a", "up:b"])
        self.assertTrue({"feature_a", "feature_b"} <= self.tables(local))

    def test_developer_renumbers_their_branch_locally_and_it_still_migrates(self):
        dev_repo = self.sb.open_pr("pr-b", {name(7, 6, "b"): feature(7, 6, "b")})
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        self.sb.merge("pr-a")
        cases.run(dev_repo, "git", "fetch", "-q", "origin")
        cases.run(dev_repo, "git", "merge", "-q", "--no-edit", "origin/main")
        refused = self.deploy(dev_repo / MIGRATIONS, self.create_db("branch"))
        self.assertEqual(refused.returncode, 1)
        self.assertIn("repair --base origin/main", refused.stdout)
        out = cases.run(dev_repo, sys.executable, str(cases.SCRIPT), "repair", "--base", "origin/main")
        self.assertEqual(json.loads(out.stdout)["status"], "renumbered")
        db = self.create_db("branch2")
        self.assertDeployed(self.deploy(dev_repo / MIGRATIONS, db), db, 8)

    # --- 5. renumbered migrations still roll back --------------------------

    def test_renumbered_migrations_roll_back_and_forward(self):
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        self.sb.open_pr("pr-b", {name(7, 6, "b1"): feature(7, 6, "b1"), name(8, 7, "b2"): feature(8, 7, "b2")})
        self.sb.merge("pr-a")
        self.sb.merge("pr-b")
        self.sb.bot()
        build = self.checkout("main", "final")
        db = self.create_db("rb")
        self.assertDeployed(self.deploy(build, db), db, 9)
        for expected in (8, 7, 6):
            self.assertEqual(self.rococo(build, db, "rb").returncode, 0)
            self.assertEqual(self.version(db), n(expected))
        self.assertFalse({"feature_a", "feature_b1", "feature_b2"} & self.tables(db))
        self.assertDeployed(self.deploy(build, db), db, 9)

    # --- 6. reverts --------------------------------------------------------

    def _a_then_b_deployed(self):
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        merge_a = self.sb.merge("pr-a")
        self.sb.bot()
        self.sb.open_pr("pr-b", {name(8, 7, "b"): feature(8, 7, "b")})
        self.sb.merge("pr-b")
        self.sb.bot()
        prod = self.create_db("prod")
        self.assertDeployed(self.deploy(self.checkout("main", "before"), prod), prod, 8)
        self.sb.promote_to_uat()  # what prod runs is on a deployed branch
        return merge_a, prod

    def test_revert_after_deploy_is_undone_on_prod_and_matches_a_fresh_build(self):
        merge_a, prod = self._a_then_b_deployed()
        self.sb.revert(merge_a)
        result = self.sb.bot()
        self.assertEqual(result["reverted"][0][1], "undone")
        build = self.checkout("main", "after")
        self.assertDeployed(self.deploy(build, prod), prod, 9)
        self.assertEqual(self.runs(prod), ["up:a", "up:b", "down:a"])
        self.assertNotIn("feature_a", self.tables(prod))
        self.assertIn("feature_b", self.tables(prod))

        fresh = self.create_db("fresh")
        self.assertDeployed(self.deploy(build, fresh), fresh, 9)
        self.assertEqual(self.tables(fresh), self.tables(prod))

        # The undo migration rolls back too: rb brings feature_a back.
        self.assertEqual(self.rococo(build, prod, "rb").returncode, 0)
        self.assertEqual(self.version(prod), n(8))
        self.assertIn("feature_a", self.tables(prod))
        self.assertDeployed(self.deploy(build, prod), prod, 9)
        self.assertNotIn("feature_a", self.tables(prod))

    def test_revert_before_deploy_is_dropped_and_the_rest_still_builds(self):
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        merge_a = self.sb.merge("pr-a")
        self.sb.bot()
        self.sb.open_pr("pr-b", {name(8, 7, "b"): feature(8, 7, "b")})
        self.sb.merge("pr-b")
        self.sb.bot()
        self.sb.revert(merge_a)
        self.assertEqual(self.sb.bot()["reverted"][0][1], "dropped")
        fresh = self.create_db("fresh")
        self.assertDeployed(self.deploy(self.checkout("main", "after"), fresh), fresh, 7)
        self.assertEqual(self.runs(fresh), ["up:b"])

    def test_revert_of_the_newest_deployed_migration(self):
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a")})
        merge_a = self.sb.merge("pr-a")
        self.sb.bot()
        prod = self.create_db("prod")
        self.assertDeployed(self.deploy(self.checkout("main", "before"), prod), prod, 7)
        self.sb.promote_to_uat()
        self.sb.revert(merge_a)
        self.sb.bot()
        self.assertDeployed(self.deploy(self.checkout("main", "after"), prod), prod, 8)
        self.assertNotIn("feature_a", self.tables(prod))

    # --- 7. hotfix that reached a deployed branch before main --------------

    def test_hotfix_on_uat_then_back_to_main_keeps_prod_and_fresh_builds_equal(self):
        self.sb.promote_to_uat()  # uat = seed (6)
        prod = self.create_db("prod")
        self.assertDeployed(self.deploy(self.checkout("uat", "uat0"), prod), prod, 6)
        self.sb.open_pr("pr-o", {name(7, 6, "o"): feature(7, 6, "o")})
        self.sb.merge("pr-o")
        self.sb.bot()  # main: O is 7 (not deployed)
        hot = self.sb.open_pr("hotfix-h", {name(7, 6, "h"): feature(7, 6, "h")}, base="origin/uat")
        cases.run(hot, "git", "push", "-q", "origin", "hotfix-h:uat")
        self.assertDeployed(self.deploy(self.checkout("uat", "uat1"), prod), prod, 7)  # prod ran H as 7
        back = self.sb.clone("back")
        cases.run(back, "git", "checkout", "-q", "-B", "backmerge", "origin/main")
        cases.run(back, "git", "merge", "-q", "--no-edit", "origin/uat")
        cases.run(back, "git", "push", "-q", "origin", "backmerge")
        self.sb.merge("backmerge")
        self.sb.bot()
        build = self.checkout("main", "after")
        self.assertTrue((build / name(7, 6, "h")).exists())
        self.assertTrue((build / name(8, 7, "o")).exists())
        self.assertDeployed(self.deploy(build, prod), prod, 8)
        self.assertEqual(self.runs(prod), ["up:h", "up:o"])
        fresh = self.create_db("fresh")
        self.assertDeployed(self.deploy(build, fresh), fresh, 8)
        self.assertEqual(self.tables(fresh), self.tables(prod))

    # --- 8. reverting a migration a later one depends on --------------------

    def _dependent(self):
        child = textwrap.dedent(f'''\
            revision = "{n(8)}"
            down_revision = "{n(7)}"


            def upgrade(migration):
                migration.execute("CREATE TABLE child_b (id int, a_id int REFERENCES feature_a (id))")
                migration.update_version_table(version=revision)


            def downgrade(migration):
                migration.execute("DROP TABLE child_b")
                migration.update_version_table(version=down_revision)
            ''')
        self.sb.open_pr("pr-a", {name(7, 6, "a"): feature(7, 6, "a").replace("(id int)", "(id int PRIMARY KEY)")})
        merge_a = self.sb.merge("pr-a")
        self.sb.bot()
        self.sb.open_pr("pr-b", {name(8, 7, "b"): child})
        self.sb.merge("pr-b")
        self.sb.bot()
        return merge_a

    def _ci_on_revert_pr(self, merge_a) -> subprocess.CompletedProcess:
        """What fresh-db CI does on the revert PR: the merge ref, numbered like the bot will, built empty."""
        repo = self.sb.clone("revert-pr")
        cases.run(repo, "git", "checkout", "-q", "-b", "revert-a")
        cases.run(repo, "git", "revert", "--no-edit", "-m", "1", merge_a)
        cases.run(repo, "git", "checkout", "-q", "--detach", "origin/main")
        cases.run(repo, "git", "merge", "-q", "--no-ff", "-m", "merge ref", "revert-a")
        cases.run(repo, sys.executable, str(cases.SCRIPT), "repair", "--since", "HEAD^1")
        return self.deploy(repo / MIGRATIONS, self.create_db("ci"))

    def test_reverting_a_migration_others_depend_on_fails_ci_before_merge(self):
        merge_a = self._dependent()
        result = self._ci_on_revert_pr(merge_a)  # dropped: child_b references a table that never exists
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Halting", result.stdout)

    def test_same_after_deploy_the_undo_fails_in_ci_not_on_prod(self):
        merge_a = self._dependent()
        self.sb.promote_to_uat()
        result = self._ci_on_revert_pr(merge_a)  # undo: DROP TABLE feature_a is blocked by child_b
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("revert_a", result.stdout)


if __name__ == "__main__":
    unittest.main()

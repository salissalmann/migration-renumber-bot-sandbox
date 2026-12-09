"""ALE-1635: the migration wrapper must fail when rococo halts but exits 0."""
import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def _load_wrapper():
    here = Path(__file__).resolve()
    for parent in here.parents:
        for candidate in (parent / "scripts" / "run_migrations.py", parent / "flask" / "scripts" / "run_migrations.py"):
            if candidate.is_file():
                spec = importlib.util.spec_from_file_location("run_migrations", candidate)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
    raise RuntimeError("run_migrations.py not found")


wrapper = _load_wrapper()

HALTED_OUTPUT = (
    "Current DB version: 0000000371\n"
    "Error applying migration 0000000372_0000000371_migration.py. Halting.\n"
    "Current DB version after error: 0000000371\n"
)


class RunMigrationsWrapperTests(unittest.TestCase):
    def test_halted_run_with_exit_zero_is_a_failure(self):
        problems = wrapper.check_result(0, HALTED_OUTPUT, "0000000371", "0000000426")
        self.assertTrue(any("Halting." in p for p in problems), problems)
        self.assertTrue(any("0000000371" in p and "0000000426" in p for p in problems), problems)

    def test_version_behind_latest_is_a_failure_even_without_halt_text(self):
        problems = wrapper.check_result(0, "", "0000000425", "0000000426")
        self.assertEqual(len(problems), 1)

    def test_nonzero_exit_is_a_failure(self):
        self.assertTrue(wrapper.check_result(2, "", "0000000426", "0000000426"))

    def test_unreadable_version_is_a_failure(self):
        self.assertTrue(wrapper.check_result(0, "", None, "0000000426"))
        self.assertTrue(wrapper.check_result(0, "", "abc", "0000000426"))

    def test_complete_run_passes(self):
        self.assertEqual(wrapper.check_result(0, "All done", "0000000426", "0000000426"), [])

    def test_db_ahead_of_image_is_not_fatal(self):
        self.assertEqual(wrapper.check_result(0, "", "0000000430", "0000000426"), [])

    def test_parse_db_version(self):
        out = "Current DB version: 0000000426\nDB version: 0000000426\n"
        self.assertEqual(wrapper.parse_db_version(out), "0000000426")
        self.assertIsNone(wrapper.parse_db_version("Current DB version: 0000000426\n"))

    def test_latest_migration_revision_ignores_non_migration_files(self):
        with tempfile.TemporaryDirectory() as d:
            for name in (
                "0000000001_0000000000_migration.py",
                "0000000002_0000000001_migration.py",
                "__init__.py",
                "notes.txt",
            ):
                (Path(d) / name).write_text("")
            (Path(d) / "__pycache__").mkdir()
            self.assertEqual(wrapper.latest_migration_revision(Path(d)), "0000000002")



def _write_chain(directory: Path, pairs) -> None:
    for name, rev, down in pairs:
        (directory / name).write_text(f'revision = "{rev}"\ndown_revision = "{down}"\n')


class PreflightAndLockTests(unittest.TestCase):
    """ALE-1811: refuse to migrate a broken chain; serialize containers with a lock."""

    ENV = {"POSTGRES_HOST": "db", "POSTGRES_PORT": "5432", "POSTGRES_USER": "u",
           "POSTGRES_PASSWORD": "p", "POSTGRES_DB": "d"}

    def _main(self, directory: Path):
        calls = []

        def fake_run(cmd):
            calls.append(cmd[-1])
            out = "DB version: 0000000002\n" if cmd[-1] == "version" else ""
            return mock.Mock(returncode=0, stdout=out)

        @contextlib.contextmanager
        def fake_lock(settings):
            calls.append("lock")
            yield
            calls.append("unlock")

        err = io.StringIO()
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch.object(wrapper, "_run", fake_run), \
                mock.patch.object(wrapper, "migration_lock", fake_lock), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = wrapper.main(["--migrations-dir", str(directory)])
        return code, calls, err.getvalue()

    def test_two_files_with_the_same_parent_are_refused_before_touching_the_db(self):
        with tempfile.TemporaryDirectory() as d:
            _write_chain(Path(d), [
                ("0000000001_0000000000_migration.py", "0000000001", "0000000000"),
                ("0000000002_0000000001_ale_1_migration.py", "0000000002", "0000000001"),
                ("0000000002_0000000001_ale_2_migration.py", "0000000002", "0000000001"),
            ])
            code, calls, err = self._main(Path(d))
        self.assertEqual(code, 1)
        self.assertEqual(calls, [])  # rococo never ran
        self.assertIn("not one chain", err)
        self.assertIn("renumber bot", err)

    def test_gap_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            _write_chain(Path(d), [
                ("0000000001_0000000000_migration.py", "0000000001", "0000000000"),
                ("0000000003_0000000002_migration.py", "0000000003", "0000000002"),
            ])
            code, calls, err = self._main(Path(d))
        self.assertEqual((code, calls), (1, []))
        self.assertIn("not reachable", err)

    def test_valid_chain_runs_rococo_inside_the_lock(self):
        with tempfile.TemporaryDirectory() as d:
            _write_chain(Path(d), [
                ("0000000001_0000000000_migration.py", "0000000001", "0000000000"),
                ("0000000002_0000000001_migration.py", "0000000002", "0000000001"),
            ])
            code, calls, err = self._main(Path(d))
        self.assertEqual(code, 0, err)
        self.assertEqual(calls, ["lock", "rf", "version", "unlock"])

    def test_missing_database_settings_fail_before_rococo(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as cwd:
            _write_chain(Path(d), [("0000000001_0000000000_migration.py", "0000000001", "0000000000")])
            env = {k: v for k, v in os.environ.items() if k not in self.ENV}
            old = os.getcwd()
            os.chdir(cwd)
            try:
                with mock.patch.dict(os.environ, env, clear=True), \
                        mock.patch.object(wrapper, "_run") as run, contextlib.redirect_stderr(io.StringIO()) as err:
                    code = wrapper.main(["--migrations-dir", d])
            finally:
                os.chdir(old)
        self.assertEqual(code, 1)
        run.assert_not_called()
        self.assertIn("POSTGRES_HOST", err.getvalue())

    def test_settings_fall_back_to_env_files_like_rococo(self):
        with tempfile.TemporaryDirectory() as cwd:
            Path(cwd, ".env.secrets").write_text("APP_ENV=local\nPOSTGRES_PASSWORD=s\n")
            Path(cwd, "local.env").write_text(
                "POSTGRES_HOST=h\nPOSTGRES_PORT=1\nPOSTGRES_USER=u\nPOSTGRES_DB=d\n")
            old = os.getcwd()
            os.chdir(cwd)
            try:
                env = {k: v for k, v in os.environ.items() if k not in self.ENV}
                with mock.patch.dict(os.environ, env, clear=True):
                    settings = wrapper.connection_settings()
            finally:
                os.chdir(old)
        self.assertEqual(settings, {"POSTGRES_HOST": "h", "POSTGRES_PORT": "1", "POSTGRES_USER": "u",
                                    "POSTGRES_PASSWORD": "s", "POSTGRES_DB": "d"})


if __name__ == "__main__":
    unittest.main()

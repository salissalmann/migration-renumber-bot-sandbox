import re
import unittest
from pathlib import Path


FNAME_RE = re.compile(r"^(\d{10})_(\d{10})_[A-Za-z0-9_]+\.py$")


def _migrations_dir():
    here = Path(__file__).resolve()
    for parent in here.parents:
        for candidate in (parent / "app" / "migrations", parent / "flask" / "app" / "migrations"):
            if candidate.is_dir():
                return candidate
    raise RuntimeError("migrations directory not found")


MIGRATIONS_DIR = _migrations_dir()


def _load_migration_pairs():
    pairs = []
    for p in MIGRATIONS_DIR.iterdir():
        m = FNAME_RE.match(p.name)
        if m:
            pairs.append((m.group(1), m.group(2)))
    return pairs


class MigrationChainTests(unittest.TestCase):
    """ALE-2180: prove the Rococo migration chain walks from version 0 to the latest file.

    A previous merge (ALE-109 mileage, PR #1290) deleted 0000000314_0000000313_migration.py,
    which silently stranded production at version 0000000313. Migration 0000000320 — the one
    that creates `custom_report_export_job` — never ran, and the scheduler_service started
    burning Rollbar quota at every tick with `relation "custom_report_export_job" does not exist`.

    Rococo's MigrationRunner walks forward strictly by filename: from current db_version X it
    looks for any file `*_<X>_migration.py`. If none exists, it stops with no error logged.
    This test catches the next time a deletion would create that same gap.
    """

    def test_chain_walks_from_zero_to_latest_with_no_gaps(self):
        pairs = _load_migration_pairs()
        self.assertTrue(pairs, "no migration files discovered")

        by_down_revision = {}
        for revision, down_revision in pairs:
            by_down_revision.setdefault(down_revision, []).append(revision)

        latest_on_disk = max(revision for revision, _ in pairs)

        current = "0000000000"
        visited = [current]
        while current in by_down_revision:
            current = sorted(by_down_revision[current])[0]
            visited.append(current)

        unreachable = sorted({revision for revision, _ in pairs} - set(visited))

        self.assertEqual(
            current,
            latest_on_disk,
            f"migration chain breaks before the latest file; walker stopped at {current}, "
            f"newest file is {latest_on_disk}",
        )
        self.assertEqual(
            unreachable,
            [],
            f"unreachable migrations (gap in the chain): {unreachable[:5]}",
        )

    def test_every_file_has_unique_revision(self):
        pairs = _load_migration_pairs()
        revisions = [revision for revision, _ in pairs]
        duplicates = sorted({r for r in revisions if revisions.count(r) > 1})
        self.assertEqual(duplicates, [], f"duplicate revisions: {duplicates}")


if __name__ == "__main__":
    unittest.main()

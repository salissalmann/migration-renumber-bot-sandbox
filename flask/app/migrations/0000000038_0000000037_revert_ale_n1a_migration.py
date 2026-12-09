"""Undo 0000000036_0000000035_ale_n1a_migration.py: it was backed out of main after it was deployed.

Added by the migration renumber bot (ALE-1811). Databases that ran the
original get its downgrade here; a fresh database runs the original and then
this, so both end with the same schema.
"""
import importlib.util
from pathlib import Path

revision = "0000000038"
down_revision = "0000000037"
ORIGINAL = "0000000036_0000000035_ale_n1a_migration.py"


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

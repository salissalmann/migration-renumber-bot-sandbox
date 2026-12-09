"""Seed: patient"""

revision = "0000000003"
down_revision = "0000000002"


def upgrade(migration):
    migration.execute("CREATE TABLE patient (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE patient")
    migration.update_version_table(version=down_revision)

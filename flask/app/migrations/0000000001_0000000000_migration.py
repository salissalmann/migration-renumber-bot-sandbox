"""Seed: organization"""

revision = "0000000001"
down_revision = "0000000000"


def upgrade(migration):
    migration.execute("CREATE TABLE organization (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE organization")
    migration.update_version_table(version=down_revision)

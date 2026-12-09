"""Seed: employee"""

revision = "0000000002"
down_revision = "0000000001"


def upgrade(migration):
    migration.execute("CREATE TABLE employee (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE employee")
    migration.update_version_table(version=down_revision)

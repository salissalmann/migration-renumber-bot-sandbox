"""ale_t2c1"""

revision = "0000000026"
down_revision = "0000000025"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t2c1 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t2c1")
    migration.update_version_table(version=down_revision)

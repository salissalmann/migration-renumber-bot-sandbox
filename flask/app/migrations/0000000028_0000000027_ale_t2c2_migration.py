"""ale_t2c2"""

revision = "0000000028"
down_revision = "0000000027"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t2c2 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t2c2")
    migration.update_version_table(version=down_revision)

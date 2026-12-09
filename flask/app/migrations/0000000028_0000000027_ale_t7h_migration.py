"""ale_t7h"""

revision = "0000000028"
down_revision = "0000000027"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t7h (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t7h")
    migration.update_version_table(version=down_revision)

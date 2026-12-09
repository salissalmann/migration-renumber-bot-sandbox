"""ale_t5d"""

revision = "0000000026"
down_revision = "0000000025"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t5d (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t5d")
    migration.update_version_table(version=down_revision)

"""ale_t6g"""

revision = "0000000027"
down_revision = "0000000026"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t6g (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t6g")
    migration.update_version_table(version=down_revision)

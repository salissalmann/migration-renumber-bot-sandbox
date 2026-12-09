"""ale_202"""

revision = "0000000008"
down_revision = "0000000007"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_202 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_202")
    migration.update_version_table(version=down_revision)

"""ale_301"""

revision = "0000000009"
down_revision = "0000000008"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_301 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_301")
    migration.update_version_table(version=down_revision)

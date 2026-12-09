"""ale_951"""

revision = "0000000021"
down_revision = "0000000020"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_951 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_951")
    migration.update_version_table(version=down_revision)

"""ale_701"""

revision = "0000000011"
down_revision = "0000000010"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_701 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_701")
    migration.update_version_table(version=down_revision)

"""ale_902"""

revision = "0000000016"
down_revision = "0000000015"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_902 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_902")
    migration.update_version_table(version=down_revision)

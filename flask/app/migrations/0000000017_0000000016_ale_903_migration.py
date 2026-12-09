"""ale_903"""

revision = "0000000017"
down_revision = "0000000016"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_903 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_903")
    migration.update_version_table(version=down_revision)

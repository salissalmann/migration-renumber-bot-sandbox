"""ale_103"""

revision = "0000000004"
down_revision = "0000000003"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_103 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_103")
    migration.update_version_table(version=down_revision)

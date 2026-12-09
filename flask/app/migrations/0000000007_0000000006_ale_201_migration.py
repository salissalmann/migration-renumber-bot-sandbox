"""ale_201"""

revision = "0000000007"
down_revision = "0000000006"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_201 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_201")
    migration.update_version_table(version=down_revision)

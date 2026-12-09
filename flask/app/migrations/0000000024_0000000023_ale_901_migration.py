"""ale_901"""

revision = "0000000024"
down_revision = "0000000023"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_901 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_901")
    migration.update_version_table(version=down_revision)

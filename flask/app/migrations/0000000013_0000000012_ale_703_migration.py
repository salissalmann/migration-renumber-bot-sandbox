"""ale_703"""

revision = "0000000013"
down_revision = "0000000012"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_703 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_703")
    migration.update_version_table(version=down_revision)

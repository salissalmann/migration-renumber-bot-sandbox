"""ale_802"""

revision = "0000000014"
down_revision = "0000000013"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_802 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_802")
    migration.update_version_table(version=down_revision)

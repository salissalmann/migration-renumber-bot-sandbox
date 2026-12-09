"""ale_102"""

revision = "0000000005"
down_revision = "0000000004"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_102 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_102")
    migration.update_version_table(version=down_revision)

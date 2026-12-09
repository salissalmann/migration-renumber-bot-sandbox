"""ale_n1a"""

revision = "0000000036"
down_revision = "0000000035"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_n1a (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_n1a")
    migration.update_version_table(version=down_revision)

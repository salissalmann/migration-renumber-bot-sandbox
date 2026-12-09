"""ale_n3g"""

revision = "0000000043"
down_revision = "0000000042"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_n3g (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_n3g")
    migration.update_version_table(version=down_revision)

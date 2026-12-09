"""ale_n3hf"""

revision = "0000000044"
down_revision = "0000000043"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_n3hf (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_n3hf")
    migration.update_version_table(version=down_revision)

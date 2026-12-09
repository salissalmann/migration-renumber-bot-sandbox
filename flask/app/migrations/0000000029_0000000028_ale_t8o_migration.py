"""ale_t8o"""

revision = "0000000029"
down_revision = "0000000028"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t8o (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t8o")
    migration.update_version_table(version=down_revision)

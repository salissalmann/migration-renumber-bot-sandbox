"""ale_t8p"""

revision = "0000000031"
down_revision = "0000000030"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t8p (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t8p")
    migration.update_version_table(version=down_revision)

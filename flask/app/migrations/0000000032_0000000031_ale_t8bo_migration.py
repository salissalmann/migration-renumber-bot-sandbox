"""ale_t8bo"""

revision = "0000000032"
down_revision = "0000000031"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t8bo (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t8bo")
    migration.update_version_table(version=down_revision)

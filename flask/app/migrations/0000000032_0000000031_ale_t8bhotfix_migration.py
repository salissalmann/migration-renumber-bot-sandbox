"""ale_t8bhotfix"""

revision = "0000000032"
down_revision = "0000000031"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t8bhotfix (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t8bhotfix")
    migration.update_version_table(version=down_revision)

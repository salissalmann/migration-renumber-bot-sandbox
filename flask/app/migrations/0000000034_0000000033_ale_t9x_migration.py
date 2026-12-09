"""ale_t9x"""

revision = "0000000034"
down_revision = "0000000033"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t9x (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t9x")
    migration.update_version_table(version=down_revision)

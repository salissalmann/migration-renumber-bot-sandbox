"""ale_t9y"""

revision = "0000000035"
down_revision = "0000000034"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t9y (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t9y")
    migration.update_version_table(version=down_revision)

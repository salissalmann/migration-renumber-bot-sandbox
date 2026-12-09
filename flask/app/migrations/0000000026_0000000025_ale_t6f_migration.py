"""ale_t6f"""

revision = "0000000026"
down_revision = "0000000025"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t6f (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t6f")
    migration.update_version_table(version=down_revision)

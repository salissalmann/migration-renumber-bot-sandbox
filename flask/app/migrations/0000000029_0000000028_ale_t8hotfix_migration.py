"""ale_t8hotfix"""

revision = "0000000029"
down_revision = "0000000028"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_t8hotfix (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_t8hotfix")
    migration.update_version_table(version=down_revision)

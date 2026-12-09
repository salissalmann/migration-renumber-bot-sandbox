"""ale_904"""

revision = "0000000019"
down_revision = "0000000018"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ale_904 (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_ale_904")
    migration.update_version_table(version=down_revision)

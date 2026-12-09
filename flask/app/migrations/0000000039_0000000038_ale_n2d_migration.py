"""ale_n2d"""

revision = "0000000039"
down_revision = "0000000038"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_n2d (id int PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_n2d")
    migration.update_version_table(version=down_revision)

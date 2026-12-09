"""ale_502"""

revision = "0000000010"
down_revision = "0000000009"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_other (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_other")
    migration.update_version_table(version=down_revision)

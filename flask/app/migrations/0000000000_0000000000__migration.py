""""""

revision = "0000000000"
down_revision = "0000000000"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_ (id serial PRIMARY KEY)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_")
    migration.update_version_table(version=down_revision)

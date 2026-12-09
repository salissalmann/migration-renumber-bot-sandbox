"""ale_n2e"""

revision = "0000000040"
down_revision = "0000000039"


def upgrade(migration):
    migration.execute("CREATE TABLE feature_n2e (id int, d_id int REFERENCES feature_n2d (id))")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE feature_n2e")
    migration.update_version_table(version=down_revision)

revision = "0000000048"
down_revision = "0000000047"


def upgrade(migration):
    migration.execute("CREATE TABLE IF NOT EXISTS t_ale_r4b (id int)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE IF EXISTS t_ale_r4b")
    migration.update_version_table(version=down_revision)

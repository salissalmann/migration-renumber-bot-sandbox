revision = "0000000047"
down_revision = "0000000046"


def upgrade(migration):
    migration.execute("CREATE TABLE IF NOT EXISTS t_ale_r3b (id int)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE IF EXISTS t_ale_r3b")
    migration.update_version_table(version=down_revision)

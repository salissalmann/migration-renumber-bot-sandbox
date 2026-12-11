revision = "0000000046"
down_revision = "0000000045"


def upgrade(migration):
    migration.execute("CREATE TABLE IF NOT EXISTS t_ale_r3a (id int)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE IF EXISTS t_ale_r3a")
    migration.update_version_table(version=down_revision)

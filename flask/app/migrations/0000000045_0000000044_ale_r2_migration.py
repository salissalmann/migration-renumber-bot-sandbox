revision = "0000000045"
down_revision = "0000000044"


def upgrade(migration):
    migration.execute("CREATE TABLE IF NOT EXISTS t_ale_r2 (id int)")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("DROP TABLE IF EXISTS t_ale_r2")
    migration.update_version_table(version=down_revision)

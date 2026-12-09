"""ale_t5e depends on ale_t5d"""

revision = "0000000027"
down_revision = "0000000026"


def upgrade(migration):
    migration.execute("ALTER TABLE feature_ale_t5d ADD COLUMN ale_t5e_col int")
    migration.update_version_table(version=revision)


def downgrade(migration):
    migration.execute("ALTER TABLE feature_ale_t5d DROP COLUMN ale_t5e_col")
    migration.update_version_table(version=down_revision)

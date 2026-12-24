"""Join the Stage 10A and Stage 8 schemas without replaying either existing migration."""

revision = "0007_world_objects"
down_revision = ("0006_cognitive_memory", "0006_world_objects")
branch_labels = None
depends_on = None


def upgrade():
    # Alembic applies whichever sibling is missing before merging their version rows.
    pass


def downgrade():
    # Splitting the version rows does not remove either feature's data.
    pass

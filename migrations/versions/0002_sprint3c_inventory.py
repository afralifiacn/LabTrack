"""Add Sprint 3C inventory keys, archival state, and immutable audit records."""

import math
import unicodedata

from alembic import op
import sqlalchemy as sa


revision = "0002_sprint3c_inventory"
down_revision = "0001_pre_alembic_baseline"
branch_labels = None
depends_on = None


def _asset_code_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().upper()


def _text_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _validate_legacy_data(connection):
    equipment = sa.table(
        "equipment",
        sa.column("id", sa.Integer),
        sa.column("asset_code", sa.String),
    )
    equipment_rows = connection.execute(
        sa.select(equipment.c.id, equipment.c.asset_code)
    ).all()
    seen_asset_codes: dict[str, int] = {}
    equipment_keys: list[tuple[int, str]] = []
    for row in equipment_rows:
        key = _asset_code_key(row.asset_code or "")
        if not key:
            raise RuntimeError(f"Equipment {row.id} has a blank asset code.")
        if key in seen_asset_codes:
            raise RuntimeError(
                f"Equipment asset-code collision after normalization: "
                f"records {seen_asset_codes[key]} and {row.id}."
            )
        seen_asset_codes[key] = row.id
        equipment_keys.append((row.id, key))

    reagents = sa.table(
        "reagents",
        sa.column("id", sa.Integer),
        sa.column("laboratory_id", sa.Integer),
        sa.column("name", sa.String),
        sa.column("batch_number", sa.String),
        sa.column("quantity", sa.Float),
        sa.column("min_threshold", sa.Float),
    )
    reagent_rows = connection.execute(
        sa.select(
            reagents.c.id,
            reagents.c.laboratory_id,
            reagents.c.name,
            reagents.c.batch_number,
            reagents.c.quantity,
            reagents.c.min_threshold,
        )
    ).all()
    seen_batches: dict[tuple[int, str, str], int] = {}
    reagent_keys: list[tuple[int, str, str]] = []
    for row in reagent_rows:
        name_key = _text_key(row.name or "")
        batch_key = _text_key(row.batch_number or "")
        if not name_key or not batch_key:
            raise RuntimeError(f"Reagent {row.id} has a blank name or batch number.")
        if (
            not math.isfinite(row.quantity)
            or row.quantity < 0
            or not math.isfinite(row.min_threshold)
            or row.min_threshold < 0
        ):
            raise RuntimeError(
                f"Reagent {row.id} has a non-finite or negative quantity/threshold."
            )
        natural_key = (row.laboratory_id, name_key, batch_key)
        if natural_key in seen_batches:
            raise RuntimeError(
                "Reagent batch collision after normalization: "
                f"records {seen_batches[natural_key]} and {row.id}."
            )
        seen_batches[natural_key] = row.id
        reagent_keys.append((row.id, name_key, batch_key))
    return equipment_keys, reagent_keys


def upgrade() -> None:
    connection = op.get_bind()
    equipment_keys, reagent_keys = _validate_legacy_data(connection)

    op.add_column("equipment", sa.Column("asset_code_key", sa.Text(), nullable=True))
    op.add_column("equipment", sa.Column("archived_at", sa.DateTime(), nullable=True))
    op.add_column("equipment", sa.Column("archived_by_id", sa.Integer(), nullable=True))
    op.add_column("reagents", sa.Column("name_key", sa.Text(), nullable=True))
    op.add_column("reagents", sa.Column("batch_number_key", sa.Text(), nullable=True))
    op.add_column("reagents", sa.Column("archived_at", sa.DateTime(), nullable=True))
    op.add_column("reagents", sa.Column("archived_by_id", sa.Integer(), nullable=True))

    for record_id, key in equipment_keys:
        connection.execute(
            sa.text("UPDATE equipment SET asset_code_key = :key WHERE id = :id"),
            {"key": key, "id": record_id},
        )
    for record_id, name_key, batch_key in reagent_keys:
        connection.execute(
            sa.text(
                "UPDATE reagents SET name_key = :name_key, "
                "batch_number_key = :batch_key WHERE id = :id"
            ),
            {"name_key": name_key, "batch_key": batch_key, "id": record_id},
        )

    with op.batch_alter_table("equipment") as batch_op:
        batch_op.alter_column("asset_code_key", existing_type=sa.Text(), nullable=False)
        batch_op.create_foreign_key(
            "fk_equipment_archived_by_id_users",
            "users",
            ["archived_by_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_unique_constraint(
            "uq_equipment_asset_code_key", ["asset_code_key"]
        )
        batch_op.create_check_constraint(
            "ck_equipment_asset_code_key_nonblank", "length(trim(asset_code_key)) > 0"
        )
        batch_op.create_check_constraint(
            "ck_equipment_archive_actor",
            "(archived_at IS NULL AND archived_by_id IS NULL) OR "
            "(archived_at IS NOT NULL AND archived_by_id IS NOT NULL)",
        )

    with op.batch_alter_table("reagents") as batch_op:
        batch_op.alter_column("name_key", existing_type=sa.Text(), nullable=False)
        batch_op.alter_column("batch_number_key", existing_type=sa.Text(), nullable=False)
        batch_op.create_foreign_key(
            "fk_reagents_archived_by_id_users",
            "users",
            ["archived_by_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_unique_constraint(
            "uq_reagents_lab_name_batch_keys",
            ["laboratory_id", "name_key", "batch_number_key"],
        )
        batch_op.create_check_constraint(
            "ck_reagents_name_key_nonblank", "length(trim(name_key)) > 0"
        )
        batch_op.create_check_constraint(
            "ck_reagents_batch_number_key_nonblank",
            "length(trim(batch_number_key)) > 0",
        )
        batch_op.create_check_constraint(
            "ck_reagents_quantity_nonnegative",
            "quantity >= 0 AND quantity <= 1.7976931348623157e308",
        )
        batch_op.create_check_constraint(
            "ck_reagents_min_threshold_nonnegative",
            "min_threshold >= 0 AND min_threshold <= 1.7976931348623157e308",
        )
        batch_op.create_check_constraint(
            "ck_reagents_archive_actor",
            "(archived_at IS NULL AND archived_by_id IS NULL) OR "
            "(archived_at IS NOT NULL AND archived_by_id IS NOT NULL)",
        )

    op.create_index("ix_equipment_archived_at", "equipment", ["archived_at"])
    op.create_index("ix_equipment_archived_by_id", "equipment", ["archived_by_id"])
    op.create_index("ix_reagents_archived_at", "reagents", ["archived_at"])
    op.create_index("ix_reagents_archived_by_id", "reagents", ["archived_by_id"])

    op.create_table(
        "inventory_audits",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("equipment_id", sa.Integer(), nullable=True),
        sa.Column("reagent_id", sa.Integer(), nullable=True),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("before_values", sa.Text(), nullable=True),
        sa.Column("after_values", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(equipment_id IS NOT NULL AND reagent_id IS NULL) OR "
            "(equipment_id IS NULL AND reagent_id IS NOT NULL)",
            name="ck_inventory_audits_one_entity",
        ),
        sa.CheckConstraint(
            "action IN ('CREATE', 'UPDATE', 'ARCHIVE')",
            name="ck_inventory_audits_action",
        ),
        sa.CheckConstraint(
            "(action = 'CREATE' AND before_values IS NULL AND after_values IS NOT NULL) OR "
            "(action IN ('UPDATE', 'ARCHIVE') AND before_values IS NOT NULL "
            "AND after_values IS NOT NULL)",
            name="ck_inventory_audits_action_snapshots",
        ),
        sa.ForeignKeyConstraint(
            ["equipment_id"], ["equipment.id"],
            name="fk_inventory_audits_equipment_id_equipment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reagent_id"], ["reagents.id"],
            name="fk_inventory_audits_reagent_id_reagents",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"],
            name="fk_inventory_audits_actor_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_inventory_audits_equipment_id", "inventory_audits", ["equipment_id"])
    op.create_index("ix_inventory_audits_reagent_id", "inventory_audits", ["reagent_id"])
    op.create_index("ix_inventory_audits_actor_id", "inventory_audits", ["actor_id"])
    op.create_index("ix_inventory_audits_action", "inventory_audits", ["action"])
    op.create_index("ix_inventory_audits_occurred_at", "inventory_audits", ["occurred_at"])

    op.execute(
        "CREATE TRIGGER trg_inventory_audits_prevent_update "
        "BEFORE UPDATE ON inventory_audits BEGIN "
        "SELECT RAISE(ABORT, 'inventory audit records are immutable'); END"
    )
    op.execute(
        "CREATE TRIGGER trg_inventory_audits_prevent_replace "
        "BEFORE INSERT ON inventory_audits "
        "WHEN EXISTS (SELECT 1 FROM inventory_audits WHERE id = NEW.id) BEGIN "
        "SELECT RAISE(ABORT, 'inventory audit records are immutable'); END"
    )
    op.execute(
        "CREATE TRIGGER trg_inventory_audits_prevent_delete "
        "BEFORE DELETE ON inventory_audits BEGIN "
        "SELECT RAISE(ABORT, 'inventory audit records are immutable'); END"
    )


def downgrade() -> None:
    connection = op.get_bind()
    audit_count = connection.scalar(
        sa.text("SELECT COUNT(*) FROM inventory_audits")
    )
    archived_equipment_count = connection.scalar(
        sa.text("SELECT COUNT(*) FROM equipment WHERE archived_at IS NOT NULL")
    )
    archived_reagent_count = connection.scalar(
        sa.text("SELECT COUNT(*) FROM reagents WHERE archived_at IS NOT NULL")
    )
    if audit_count or archived_equipment_count or archived_reagent_count:
        raise RuntimeError(
            "Refusing to downgrade Sprint 3C inventory data; audit or archive history exists."
        )

    op.execute("DROP TRIGGER trg_inventory_audits_prevent_update")
    op.execute("DROP TRIGGER trg_inventory_audits_prevent_replace")
    op.execute("DROP TRIGGER trg_inventory_audits_prevent_delete")
    op.drop_table("inventory_audits")
    op.drop_index("ix_equipment_archived_at", table_name="equipment")
    op.drop_index("ix_equipment_archived_by_id", table_name="equipment")
    op.drop_index("ix_reagents_archived_at", table_name="reagents")
    op.drop_index("ix_reagents_archived_by_id", table_name="reagents")

    with op.batch_alter_table("equipment") as batch_op:
        batch_op.drop_constraint("ck_equipment_archive_actor", type_="check")
        batch_op.drop_constraint("ck_equipment_asset_code_key_nonblank", type_="check")
        batch_op.drop_constraint("uq_equipment_asset_code_key", type_="unique")
        batch_op.drop_constraint("fk_equipment_archived_by_id_users", type_="foreignkey")
        batch_op.drop_column("archived_by_id")
        batch_op.drop_column("archived_at")
        batch_op.drop_column("asset_code_key")

    with op.batch_alter_table("reagents") as batch_op:
        batch_op.drop_constraint("ck_reagents_archive_actor", type_="check")
        batch_op.drop_constraint("ck_reagents_min_threshold_nonnegative", type_="check")
        batch_op.drop_constraint("ck_reagents_quantity_nonnegative", type_="check")
        batch_op.drop_constraint("ck_reagents_batch_number_key_nonblank", type_="check")
        batch_op.drop_constraint("ck_reagents_name_key_nonblank", type_="check")
        batch_op.drop_constraint("uq_reagents_lab_name_batch_keys", type_="unique")
        batch_op.drop_constraint("fk_reagents_archived_by_id_users", type_="foreignkey")
        batch_op.drop_column("archived_by_id")
        batch_op.drop_column("archived_at")
        batch_op.drop_column("batch_number_key")
        batch_op.drop_column("name_key")
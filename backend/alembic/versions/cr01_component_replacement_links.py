"""deduplicate generated component replacements and prevent duplicate links

Revision ID: cr01_component_replacement_links
Revises: rp01_seed_recurring_periods, tx02_revision_grade2_taxonomy, uc01_backfill_unit_conversions
Create Date: 2026-12-14
"""

from alembic import op


revision = "cr01_component_replacement_links"
down_revision = (
    "rp01_seed_recurring_periods",
    "tx02_revision_grade2_taxonomy",
    "uc01_backfill_unit_conversions",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Duplicate auto-generated children for the same component are collapsed.
    # When their replacement-only values disagree, clear Life and Notes rather
    # than assigning one component's values to another by guesswork.
    # Execute this PostgreSQL procedural block through the driver directly.
    # Alembic's op.execute() wraps strings in SQLAlchemy text(), which treats
    # the JSON literal keys/values below (for example `"life":null`) as named
    # bind parameters. The block has no bind parameters; it is PostgreSQL
    # PL/pgSQL and must be sent unchanged.
    op.get_bind().exec_driver_sql(
        """
        DO $$
        DECLARE
            duplicate_group record;
            keeper_id uuid;
            keeper_extra jsonb;
            conflicting_private_values boolean;
        BEGIN
            FOR duplicate_group IN
                SELECT extra_fields->>'_syncedSourceId' AS source_id,
                       array_agg(id) AS row_ids
                FROM activity_data
                WHERE ui_table_key = 'componentRepl'
                  AND extra_fields->>'_syncedFromConstruction' = 'true'
                  AND nullif(extra_fields->>'_syncedSourceId', '') IS NOT NULL
                GROUP BY extra_fields->>'_syncedSourceId'
                HAVING count(*) > 1
            LOOP
                SELECT id, coalesce(extra_fields, '{}'::jsonb)
                INTO keeper_id, keeper_extra
                FROM activity_data
                WHERE id = ANY(duplicate_group.row_ids)
                ORDER BY updated_at DESC NULLS LAST, created_at DESC, id DESC
                LIMIT 1;

                SELECT EXISTS (
                    SELECT 1
                    FROM activity_data duplicate_row
                    WHERE duplicate_row.id = ANY(duplicate_group.row_ids)
                      AND (
                        duplicate_row.extra_fields->'life' IS DISTINCT FROM keeper_extra->'life'
                        OR duplicate_row.extra_fields->'notes' IS DISTINCT FROM keeper_extra->'notes'
                        OR duplicate_row.extra_fields->'notes_author' IS DISTINCT FROM keeper_extra->'notes_author'
                        OR duplicate_row.extra_fields->'notes_date' IS DISTINCT FROM keeper_extra->'notes_date'
                      )
                ) INTO conflicting_private_values;

                IF conflicting_private_values THEN
                    UPDATE activity_data
                    SET extra_fields = coalesce(extra_fields, '{}'::jsonb)
                        || '{"life":null,"notes":null,"notes_author":null,"notes_date":null}'::jsonb
                    WHERE id = keeper_id;
                    DELETE FROM emissions_results WHERE activity_data_id = keeper_id;
                END IF;

                DELETE FROM activity_data
                WHERE id = ANY(duplicate_group.row_ids)
                  AND id <> keeper_id;
            END LOOP;
        END $$;
        """
    )
    op.get_bind().exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_activity_data_component_replacement_source
        ON activity_data ((extra_fields->>'_syncedSourceId'))
        WHERE ui_table_key = 'componentRepl'
          AND extra_fields->>'_syncedFromConstruction' = 'true'
          AND nullif(extra_fields->>'_syncedSourceId', '') IS NOT NULL
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "DROP INDEX IF EXISTS uq_activity_data_component_replacement_source"
    )

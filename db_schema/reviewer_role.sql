-- Defines least-privilege roles for runtime review and elevated database maintenance.
-- Optional runtime role setup. Run as the schema owner AFTER the schema migration.
-- This script DOES NOT change DATABASE_URL or set/print a password.
-- Set a strong password securely (e.g. psql \password review_app), then test a
-- separate connection before changing the API's server-side DATABASE_URL.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'review_app') THEN
        CREATE ROLE review_app NOINHERIT LOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
END $$;

DO $$
DECLARE
    area_schema text;
    table_name text;
BEGIN
    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
        GRANT USAGE ON SCHEMA extensions TO review_app;
    END IF;
    FOREACH area_schema IN ARRAY ARRAY['a2_footprints'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = area_schema) THEN
            CONTINUE;
        END IF;
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO review_app', area_schema);
        FOREACH table_name IN ARRAY ARRAY['candidate', 'review', 'scanned_area', 'detection',
            'detection_event', 'household', 'household_identity', 'frame_build',
            'ai_building_check', 'ai_duplicate_check', 'grid_review_section', 'grid_community_review',
            'agent_sessions', 'paint_later_point', 'baseline_footprint', 'scan_grid_cell', 'deployment_identity'] LOOP
            IF to_regclass(format('%I.%I', area_schema, table_name)) IS NULL THEN
                CONTINUE;
            END IF;
            -- Restrict to named application tables, never auth/storage or future tables.
            EXECUTE format('REVOKE ALL ON %I.%I FROM review_app', area_schema, table_name);
            EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', area_schema, table_name);
            IF table_name = 'deployment_identity' THEN
                EXECUTE format('GRANT SELECT ON %I.%I TO review_app', area_schema, table_name);
                EXECUTE format('DROP POLICY IF EXISTS review_app_read ON %I.%I', area_schema, table_name);
                EXECUTE format('CREATE POLICY review_app_read ON %I.%I FOR SELECT TO review_app USING (true)', area_schema, table_name);
                CONTINUE;
            END IF;
            EXECUTE format('GRANT SELECT, INSERT ON %I.%I TO review_app', area_schema, table_name);
            EXECUTE format('DROP POLICY IF EXISTS review_app_read ON %I.%I', area_schema, table_name);
            EXECUTE format('CREATE POLICY review_app_read ON %I.%I FOR SELECT TO review_app USING (true)', area_schema, table_name);
            EXECUTE format('DROP POLICY IF EXISTS review_app_insert ON %I.%I', area_schema, table_name);
            EXECUTE format('CREATE POLICY review_app_insert ON %I.%I FOR INSERT TO review_app WITH CHECK (true)', area_schema, table_name);
            EXECUTE format('DROP POLICY IF EXISTS review_app_update ON %I.%I', area_schema, table_name);
            EXECUTE format('DROP POLICY IF EXISTS review_app_delete ON %I.%I', area_schema, table_name);
            IF table_name = 'detection_event' THEN
                EXECUTE format('GRANT DELETE ON %I.%I TO review_app', area_schema, table_name);
                EXECUTE format(
                    'CREATE POLICY review_app_delete ON %I.%I FOR DELETE TO review_app USING (action = %L)',
                    area_schema, table_name, 'scan_insert');
            ELSIF table_name = 'household_identity' THEN
                -- EXCLUSIVE table locks need UPDATE permission; no UPDATE policy
                -- is granted, so the runtime still cannot rewrite ledger rows.
                EXECUTE format('GRANT UPDATE ON %I.%I TO review_app', area_schema, table_name);
            ELSIF table_name <> 'frame_build' THEN
                EXECUTE format('GRANT UPDATE, DELETE ON %I.%I TO review_app', area_schema, table_name);
                EXECUTE format('CREATE POLICY review_app_update ON %I.%I FOR UPDATE TO review_app USING (true) WITH CHECK (true)', area_schema, table_name);
                EXECUTE format('CREATE POLICY review_app_delete ON %I.%I FOR DELETE TO review_app USING (true)', area_schema, table_name);
            END IF;
        END LOOP;
        EXECUTE format('GRANT SELECT ON %I.v_frame_drift, %I.v_rejected_without_reason TO review_app', area_schema, area_schema);
        EXECUTE format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO review_app', area_schema);
        -- Import reserves explicit IDs; only this sequence needs setval().
        EXECUTE format('GRANT UPDATE ON SEQUENCE %s TO review_app',
            pg_get_serial_sequence(format('%I.detection', area_schema), 'id'));
    END LOOP;
END $$;

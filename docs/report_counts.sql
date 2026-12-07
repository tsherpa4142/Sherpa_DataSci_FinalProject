-- Run with psql -X -qAt -v ON_ERROR_STOP=1. Prints one JSON document.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path TO a2_footprints, extensions, public;
SET LOCAL TIME ZONE 'UTC';

WITH grid AS (
    SELECT cell_id, west_m, south_m, state, scan_count, started_at, completed_at,
           round(ST_Area(ST_Transform(geom, 32617))::numeric, 2) AS area_m2
    FROM scan_grid_cell
    WHERE size_m = 500
), eligible AS (
    SELECT d.id, s.cell_id, ST_Area(ST_Transform(d.geom, 32617)) AS area_m2
    FROM detection d
    LEFT JOIN scanned_area s ON s.id = d.scan_id
    WHERE d.review_status = 'confirmed' AND d.superseded_by IS NULL
), cell_counts AS (
    SELECT cell_id, count(*) AS n
    FROM eligible
    GROUP BY cell_id
), cells AS (
    SELECT g.west_m, g.south_m, g.scan_count, g.completed_at, g.area_m2,
           COALESCE(c.n, 0) AS exportable
    FROM grid g
    LEFT JOIN cell_counts c USING (cell_id)
), areas AS (
    SELECT CASE WHEN area_m2 < 50 THEN 0 WHEN area_m2 < 150 THEN 50
                WHEN area_m2 < 500 THEN 150 ELSE 500 END AS lower_m2,
           count(*) AS total
    FROM eligible
    GROUP BY 1
)
SELECT jsonb_pretty(jsonb_build_object(
    'grid', (SELECT jsonb_build_object(
        'size_m', 500,
        'total', count(*),
        'completed', count(*) FILTER (WHERE scan_count > 0),
        'total_passes', sum(scan_count),
        'first_start', min(started_at),
        'first_completion', min(completed_at),
        'last_completion', max(completed_at),
        'clipped_area_km2', round(sum(area_m2) / 1000000, 3)
    ) FROM grid),
    'grid_states', (SELECT jsonb_object_agg(state, n) FROM
        (SELECT state, count(*) AS n FROM grid GROUP BY state) s),
    'exportable', (SELECT jsonb_build_object(
        'total', count(*),
        'with_500m_cell', count(*) FILTER (WHERE cell_id IN (SELECT cell_id FROM grid)),
        'area_q10_m2', round((percentile_cont(0.10) WITHIN GROUP (ORDER BY area_m2))::numeric, 2),
        'area_q25_m2', round((percentile_cont(0.25) WITHIN GROUP (ORDER BY area_m2))::numeric, 2),
        'area_median_m2', round((percentile_cont(0.50) WITHIN GROUP (ORDER BY area_m2))::numeric, 2),
        'area_q75_m2', round((percentile_cont(0.75) WITHIN GROUP (ORDER BY area_m2))::numeric, 2),
        'area_q90_m2', round((percentile_cont(0.90) WITHIN GROUP (ORDER BY area_m2))::numeric, 2)
    ) FROM eligible),
    'area_groups', (SELECT jsonb_agg(to_jsonb(areas) ORDER BY lower_m2) FROM areas),
    'detections_by_status', (SELECT jsonb_object_agg(review_status, n) FROM
        (SELECT review_status, count(*) AS n FROM detection GROUP BY review_status) s),
    'events_by_action', (SELECT jsonb_object_agg(action, n) FROM
        (SELECT action, count(*) AS n FROM detection_event GROUP BY action) e),
    'model_revisions', (SELECT jsonb_agg(DISTINCT model_version ORDER BY model_version) FROM detection),
    'cells', (SELECT jsonb_agg(to_jsonb(cells) ORDER BY south_m, west_m) FROM cells)
));
COMMIT;

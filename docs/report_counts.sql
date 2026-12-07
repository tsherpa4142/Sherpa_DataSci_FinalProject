-- Run with psql -X -qAt -v ON_ERROR_STOP=1. Prints one JSON document.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path TO a2_footprints, extensions, public;
SET LOCAL TIME ZONE 'UTC';

-- Keep every polygon in its own layer's denominator. One polygon may
-- intersect several neighbors. Only its highest pairwise IoU counts.
WITH pairs AS MATERIALIZED (
    SELECT b.footprint_id, d.id, overlap.area_m2 /
        NULLIF(ST_Area(projected.b) + ST_Area(projected.d) - overlap.area_m2, 0) AS iou
    FROM baseline_footprint b
    JOIN detection d ON d.review_status = 'confirmed' AND ST_Intersects(b.geom, d.geom)
    CROSS JOIN LATERAL (
        SELECT ST_Transform(b.geom, 32617) AS b, ST_Transform(d.geom, 32617) AS d
    ) projected
    CROSS JOIN LATERAL (
        SELECT ST_Area(ST_Intersection(projected.b, projected.d)) AS area_m2
    ) overlap
    WHERE overlap.area_m2 > 0
), baseline AS (
    SELECT b.footprint_id, ST_Area(ST_Transform(b.geom, 32617)) AS area_m2,
           COALESCE(p.best, 0) AS best
    FROM baseline_footprint b
    LEFT JOIN (SELECT footprint_id, max(iou) AS best FROM pairs GROUP BY footprint_id) p
        USING (footprint_id)
), project AS (
    SELECT d.id, COALESCE(p.best, 0) AS best
    FROM detection d LEFT JOIN (SELECT id, max(iou) AS best FROM pairs GROUP BY id) p USING (id)
    WHERE d.review_status = 'confirmed'
), bands AS (
    SELECT CASE WHEN area_m2 < 50 THEN 0 WHEN area_m2 < 150 THEN 50
                WHEN area_m2 < 500 THEN 150 ELSE 500 END AS lower_m2,
           count(*) AS total, count(*) FILTER (WHERE best > 0) AS overlapping,
           count(*) FILTER (WHERE best >= 0.5) AS iou_50
    FROM baseline GROUP BY 1
), grid AS (
    SELECT count(*) AS total, count(*) FILTER (WHERE scan_count > 0) AS scanned,
           min(completed_at) AS first_completion, max(completed_at) AS last_completion
    FROM scan_grid_cell WHERE size_m = 500
)
SELECT jsonb_pretty(jsonb_build_object(
    'grid_500m', (SELECT to_jsonb(grid) FROM grid),
    'latest_detection_event', (SELECT max(created_at) FROM detection_event),
    'detection_status', (SELECT jsonb_object_agg(review_status, n) FROM
        (SELECT review_status, count(*) n FROM detection GROUP BY 1) s),
    'event_counts', (SELECT jsonb_object_agg(action, n) FROM
        (SELECT action, count(*) n FROM detection_event GROUP BY 1) e),
    'model_versions', (SELECT jsonb_agg(DISTINCT model_version) FROM detection),
    'baseline_sources', (SELECT jsonb_agg(DISTINCT source) FROM baseline_footprint),
    'baseline_by_area', (SELECT jsonb_agg(to_jsonb(bands) ORDER BY lower_m2) FROM bands),
    'project', (SELECT jsonb_build_object('total', count(*),
        'overlapping', count(*) FILTER (WHERE best > 0),
        'iou_50', count(*) FILTER (WHERE best >= 0.5)) FROM project)
));
COMMIT;

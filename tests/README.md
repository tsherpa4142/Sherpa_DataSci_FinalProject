# Run the project checks

From the repository root, run `npm test` for the map, review controls and API clients. Run `npm run build` to check TypeScript and build the production bundle.

The Python tests require a disposable local PostgreSQL database with PostGIS available. The test account needs permission to create the extension and a temporary schema. With a database named `cv_review_test` and local authentication configured, run:

```sh
TEST_DATABASE_URL=postgresql://localhost/cv_review_test npm run test:backend
```

The suite creates a separate schema, clears its test rows between cases and drops it when the session ends. It exercises scan leases, geometry filters, status transitions, merges, splits and GIS exports.

Run `python3.11 scripts/checks/check_history.py` to check committed Git objects for local data, oversized files and credential patterns. To verify the numbers in the paper, follow the [report reproduction notes](../docs/PROJECT_REPORT.md).

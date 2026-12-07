"""Tests for grid_cells indexing helpers."""
from __future__ import annotations

import grid_cells as gc


def test_cell_id_at_matches_build_grid():
    aoi = (-84.04, 42.19, -83.39, 42.39)
    cell_m = 400.0
    overlap = 0.0
    cells = {cid: bbox for cid, bbox in gc.build_grid(aoi, cell_m, overlap)}
    # Sample a few cell centers — must resolve back to the same id.
    for cid, (w, s, e, n) in list(cells.items())[:: max(1, len(cells) // 20)]:
        lng, lat = gc.bbox_center((w, s, e, n))
        assert gc.cell_id_at(lng, lat, aoi=aoi, cell_m=cell_m, overlap=overlap) == cid


def test_cell_id_at_outside_aoi():
    assert gc.cell_id_at(-180.0, 0.0, aoi=gc.STUDY_BBOX, cell_m=400, overlap=0) is None


def test_clipped_north_east_edges_still_belong_to_the_last_cell():
    aoi = (-84.04, 42.19, -83.39, 42.39)
    cells = gc.build_grid(aoi, 400, 0)
    last_id, (west, south, east, north) = cells[-1]
    assert gc.cell_id_at(east, north, aoi=aoi, cell_m=400, overlap=0) == last_id
    assert gc.cell_id_at(east, (south + north) / 2, aoi=aoi, cell_m=400, overlap=0) == last_id
    assert gc.cell_id_at((west + east) / 2, north, aoi=aoi, cell_m=400, overlap=0) == last_id

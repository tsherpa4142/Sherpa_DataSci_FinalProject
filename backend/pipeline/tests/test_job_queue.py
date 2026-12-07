"""Tests for the background scan/paint job queue.

The properties that matter: a submitted job always reaches a terminal state, a
failure keeps the HTTP meaning it would have had synchronously, the queue has a
ceiling, and a job that has not started can be cancelled.
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi import HTTPException

import job_queue


@pytest.fixture(autouse=True)
def clean_jobs():
    job_queue.reset()
    yield
    job_queue.reset()


def wait_for(job_id: str, *, states=("done", "error", "cancelled"), timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = job_queue.get(job_id)
        if job and job.status in states:
            return job
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} never reached {states}")


def test_a_submitted_job_runs_and_keeps_its_result():
    job = job_queue.submit("scan", lambda: {"count": 3})
    # No assertion on the status here: a fast job can finish before this line,
    # and reporting "done" straight away is the honest answer, not a bug.
    done = wait_for(job.id)
    assert done.status == "done"
    assert done.result == {"count": 3}
    assert done.public()["result"] == {"count": 3}
    assert done.finished_at >= done.started_at


def test_failures_keep_the_status_code_they_would_have_had():
    def boom():
        raise HTTPException(502, "the segmentation backend is unreachable.")

    job = job_queue.submit("scan", boom)
    failed = wait_for(job.id)

    assert failed.status == "error"
    assert failed.error_status == 502
    assert failed.error == "the segmentation backend is unreachable."


def test_an_unexpected_exception_becomes_a_500():
    job = job_queue.submit("scan", lambda: 1 / 0)
    failed = wait_for(job.id)
    assert failed.status == "error"
    assert failed.error_status == 500
    assert "division" in failed.error


def test_only_one_job_runs_at_a_time():
    """The CV backend holds one model; two concurrent scans help nobody."""
    concurrent = 0
    peak = 0
    lock = threading.Lock()
    release = threading.Event()

    def work():
        nonlocal concurrent, peak
        with lock:
            concurrent += 1
            peak = max(peak, concurrent)
        release.wait(2.0)
        with lock:
            concurrent -= 1
        return "ok"

    jobs = [job_queue.submit("scan", work) for _ in range(3)]
    time.sleep(0.15)
    release.set()
    for j in jobs:
        wait_for(j.id)

    assert peak <= job_queue.MAX_CONCURRENT_JOBS


def test_queued_jobs_report_how_many_are_ahead():
    release = threading.Event()
    first = job_queue.submit("scan", lambda: release.wait(2.0))
    second = job_queue.submit("scan", lambda: "second")
    time.sleep(0.05)

    assert job_queue.get(second.id).queue_position == 1
    release.set()
    wait_for(second.id)
    assert job_queue.get(second.id).queue_position is None


def test_the_queue_has_a_ceiling(monkeypatch):
    monkeypatch.setattr(job_queue, "MAX_QUEUED_JOBS", 2)
    release = threading.Event()
    job_queue.submit("scan", lambda: release.wait(2.0))
    job_queue.submit("scan", lambda: release.wait(2.0))
    time.sleep(0.05)
    job_queue.submit("scan", lambda: "waiting")

    with pytest.raises(job_queue.QueueFullError):
        job_queue.submit("scan", lambda: "one too many")
    release.set()


def test_a_queued_job_can_be_cancelled_but_a_running_one_cannot():
    release = threading.Event()
    running = job_queue.submit("scan", lambda: release.wait(2.0))
    queued = job_queue.submit("scan", lambda: "never runs")
    time.sleep(0.05)

    assert job_queue.cancel(queued.id) is True
    assert job_queue.get(queued.id).status == "cancelled"
    assert job_queue.cancel(running.id) is False

    release.set()
    wait_for(running.id)


def test_expired_jobs_are_forgotten(monkeypatch):
    monkeypatch.setattr(job_queue, "JOB_TTL_SECONDS", 0)
    job = job_queue.submit("scan", lambda: "done")
    wait_for(job.id)

    # Pruning happens on the next submit, not on a timer.
    job_queue.submit("scan", lambda: "later")
    assert job_queue.get(job.id) is None


def test_unfinished_jobs_survive_pruning(monkeypatch):
    monkeypatch.setattr(job_queue, "JOB_TTL_SECONDS", 0)
    release = threading.Event()
    running = job_queue.submit("scan", lambda: release.wait(2.0))
    time.sleep(0.05)

    job_queue.submit("scan", lambda: "later")
    assert job_queue.get(running.id) is not None
    release.set()
    wait_for(running.id)


# --- wired into the real app --------------------------------------------------


@pytest.fixture()
def client(tmp_db):
    from fastapi.testclient import TestClient

    import review_api

    return TestClient(review_api.app)


def test_scan_job_returns_a_ticket_and_then_the_same_result_as_the_sync_route(
    client, monkeypatch
):
    import review_api

    payload = {"type": "FeatureCollection", "features": [], "count": 0}
    monkeypatch.setattr(review_api, "_scan_sync", lambda body: payload)

    submitted = client.post(
        "/api/jobs/scan", json={"bbox": [-83.75, 42.24, -83.745, 42.245]}
    )
    assert submitted.status_code == 200
    job_id = submitted.json()["job_id"]

    finished = wait_for(job_id)
    assert finished.status == "done"
    polled = client.get(f"/api/jobs/{job_id}")
    assert polled.status_code == 200
    assert polled.json()["result"] == payload


def test_a_bad_bbox_is_rejected_at_submit_not_thirty_seconds_later(client):
    # Inverted extent: no point occupying a worker to discover this.
    res = client.post("/api/jobs/scan", json={"bbox": [-83.7, 42.25, -83.75, 42.24]})
    assert res.status_code == 400
    assert "west < east" in res.json()["detail"]


def test_an_oversized_scan_is_rejected_at_submit(client):
    res = client.post("/api/jobs/scan", json={"bbox": [-84.7, 41.65, -82.7, 43.15]})
    assert res.status_code == 413


def test_a_failed_job_reports_the_status_it_would_have_had_synchronously(
    client, monkeypatch
):
    import review_api
    from fastapi import HTTPException

    def boom(_body):
        raise HTTPException(502, "the segmentation backend is unreachable.")

    monkeypatch.setattr(review_api, "_scan_sync", boom)
    job_id = client.post(
        "/api/jobs/scan", json={"bbox": [-83.75, 42.24, -83.745, 42.245]}
    ).json()["job_id"]
    wait_for(job_id)

    polled = client.get(f"/api/jobs/{job_id}")
    assert polled.status_code == 502
    assert polled.json()["detail"] == "the segmentation backend is unreachable."


def test_polling_an_unknown_job_is_a_404(client):
    assert client.get("/api/jobs/does-not-exist").status_code == 404


def test_the_job_list_reports_the_queue_limits(client):
    body = client.get("/api/jobs").json()
    assert body["max_concurrent"] == job_queue.MAX_CONCURRENT_JOBS
    assert body["max_queued"] == job_queue.MAX_QUEUED_JOBS
    assert isinstance(body["jobs"], list)

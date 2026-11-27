import json
import threading
import time
from typing import Any

import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient

from pal.jobs import LogFollower, _tail, log_tail
from pal.web.app import create_app


def test_follower_tails_then_appends(tmp_path):
    log = tmp_path / "job.log"
    follower = LogFollower(tmp_path, lines=2)
    assert follower.poll() == [] and follower.caught_up  # no log yet
    log.write_text("a\nb\nc\n")
    assert follower.poll() == [
        ("reset", {"text": "b\nc\n", "skipped_bytes": 2, "skipped_lines": 1})
    ]
    assert follower.poll() == []
    with log.open("ab") as f:
        f.write("d\né".encode()[:-1])  # stops part way through a character
    assert follower.poll() == [("append", "d\n")]
    assert follower.caught_up  # the partial character is held, not re-read
    with log.open("ab") as f:
        f.write("é".encode()[-1:] + b"\n")
    assert follower.poll() == [("append", "é\n")]
    # Truncated or replaced: start again from the tail
    log.write_text("new\n")
    assert follower.poll() == [
        ("reset", {"text": "new\n", "skipped_bytes": 0, "skipped_lines": 0})
    ]


def test_tail_of_a_large_log(tmp_path):
    (tmp_path / "job.log").write_text("".join(f"line {i}\n" for i in range(200_000)))
    assert log_tail({"workdir": str(tmp_path)}, 2) == "line 199998\nline 199999\n"
    # Counts what came before, beyond the part read for the tail
    tail = _tail(tmp_path / "job.log", 2)
    assert tail.skipped_lines == 199_998
    assert tail.skipped_bytes == (tmp_path / "job.log").stat().st_size - 24


def test_tail_counts(tmp_path):
    log = tmp_path / "job.log"
    log.write_text("a\nb\nc")  # no final newline
    tail = _tail(log, 2)
    assert (tail.text, tail.skipped_bytes, tail.skipped_lines) == ("b\nc", 2, 1)
    tail = _tail(log, 10)
    assert (tail.text, tail.skipped_bytes, tail.skipped_lines) == ("a\nb\nc", 0, 0)


def test_follower_says_how_much_it_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(LogFollower, "MAX_CHUNK", 10)
    log = tmp_path / "job.log"
    log.write_text("x\n")
    follower = LogFollower(tmp_path, lines=5)
    follower.poll()
    with log.open("a") as f:
        f.write("".join(f"{i:04d}\n" for i in range(5)))  # 25 bytes
    events = follower.poll()
    assert events[0] == (
        "append",
        "\n[... 3 lines, 15 bytes skipped: see plain text ...]\n",
    )
    assert events[1] == ("append", "0003\n0004\n")


def test_plain_text_is_the_whole_log(client_and_job):
    client, engine, job_id, log = client_and_job
    text = "".join(f"line {i}\n" for i in range(1000))
    log.write_text(text)
    response = client.get(f"/api/jobs/{job_id}/log")
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == text
    assert client.get(f"/api/jobs/{job_id}/log?lines=2").text == "line 998\nline 999\n"


@pytest.fixture
def client_and_job(factory, monkeypatch):
    monkeypatch.setattr("pal.web.api.LOG_POLL_SECONDS", 0.05)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    workdir = factory.root / "job1"
    workdir.mkdir()
    job_id = engine.db.create_job(
        stage="integrate",
        target="run:1",
        approach="default-v1",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir=str(workdir),
    )
    with TestClient(app) as client:
        yield client, engine, job_id, workdir / "job.log"


def _events(response) -> list[tuple[str, Any]]:
    out = []
    for block in response.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((fields["event"], json.loads(fields["data"])))
    return out


def test_stream_of_a_finished_job(client_and_job):
    client, engine, job_id, log = client_and_job
    log.write_text("done here\n")
    engine.db.update_job(job_id, state="done", exit_code=0)
    assert client.get(f"/api/jobs/{job_id}").json()["state"] == "done"
    response = client.get(f"/api/jobs/{job_id}/log/stream")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert _events(response) == [
        ("reset", {"text": "done here\n", "skipped_bytes": 0, "skipped_lines": 0}),
        ("state", {"state": "done", "exit_code": 0}),
        ("end", None),
    ]
    assert client.get("/api/jobs/999/log/stream").status_code == 404


def test_stream_follows_a_running_job(client_and_job):
    client, engine, job_id, log = client_and_job
    engine.db.update_job(job_id, state="running")
    log.write_text("start\n")

    def job():
        for i in range(3):
            time.sleep(0.1)
            with log.open("a") as f:
                f.write(f"step {i}\n")
        time.sleep(0.1)
        engine.db.update_job(job_id, state="failed", exit_code=2)

    thread = threading.Thread(target=job)
    thread.start()
    events = _events(client.get(f"/api/jobs/{job_id}/log/stream"))
    thread.join()
    assert events[0] == (
        "reset",
        {"text": "start\n", "skipped_bytes": 0, "skipped_lines": 0},
    )
    assert events[1] == ("state", {"state": "running", "exit_code": None})
    text = "".join(
        data["text"] if event == "reset" else data
        for event, data in events
        if event in ("reset", "append")
    )
    assert text == "start\nstep 0\nstep 1\nstep 2\n"
    assert ("state", {"state": "failed", "exit_code": 2}) in events
    assert events[-1] == ("end", None)

"""Renaming a dataset moves its results with it (rename.py)."""

from test_api import _base, app_client  # noqa: F401 - the fixture

from pal.pipeline import target_state


def _reduced(client, engine):
    client.post("/api/annotate", json={"runs": "1-2", "sample": "cld", "tags": ["A"]})
    client.post("/api/confirm", json={"runs": [1, 2]})
    for _ in range(6):
        engine.scheduler.tick()
    (reduce,) = engine.db.jobs(stage="reduce")
    assert reduce["state"] == "done" and reduce["target"] == "dataset:cld_a"
    (downstream,) = engine.db.jobs(stage="downstream")
    assert downstream["state"] == "done"
    return reduce, downstream


def _rename(client, engine, body):
    preview = client.post(
        "/api/config/datasets/preview",
        json={"base_hash": _base(engine), "original": "cld_a", **body},
    ).json()
    r = client.post(
        "/api/config/commit",
        json={
            "new_text": preview["new_text"],
            "base_hash": preview["base_hash"],
            "message": preview["message"],
            "renames": preview["renames"],
        },
    )
    assert r.status_code == 200, r.json()
    return preview


def test_rename_keeps_results(app_client):  # noqa: F811
    client, engine = app_client
    reduce, downstream = _reduced(client, engine)
    jobs_before = len(engine.db.jobs())

    preview = _rename(
        client, engine, {"name": "cld_early", "sample": "cld", "tags": "A"}
    )
    assert preview["renames"] == {"cld_a": "cld_early"}
    assert preview["message"] == "Rename dataset cld_early (was cld_a)"
    assert preview["notes"] == [
        "cld_a's jobs move to the new name (1 reduce, 1 dimple). Those that "
        "are current stay current, so nothing is redone for the rename."
    ]
    # Nothing is lost or new: the results move
    assert preview["impact"]["empty"], preview["impact"]

    config, db = engine.config, engine.db
    assert db.job(reduce["id"])["target"] == "dataset:cld_early"
    assert db.job(downstream["id"])["target"] == "product:cld_early/all"
    assert {p["dataset"] for p in db.products()} == {"cld_early"}
    assert target_state(config, db, "reduce", "dataset:cld_early").status == "current"
    product = target_state(config, db, "downstream", "product:cld_early/all")
    assert product.status == "current"
    # ... so nothing is reprocessed
    for _ in range(3):
        engine.scheduler.tick()
    assert len(engine.db.jobs()) == jobs_before
    datasets = {d["name"]: d for d in client.get("/api/datasets").json()}
    assert "cld_a" not in datasets
    assert datasets["cld_early"]["reduce"]["status"] == "current"
    assert datasets["cld_early"]["latest_done"]["id"] == reduce["id"]


def test_rename_with_a_new_rule_is_stale(app_client):  # noqa: F811
    client, engine = app_client
    reduce, _ = _reduced(client, engine)
    _rename(client, engine, {"name": "cld_one", "sample": "cld", "runs": "1"})
    # The old result moved, but isn't what the new rule makes
    state = target_state(engine.config, engine.db, "reduce", "dataset:cld_one")
    assert state.latest_job and state.latest_job["id"] == reduce["id"]
    assert state.status != "current"


def test_rename_commit_must_match(app_client):  # noqa: F811
    client, engine = app_client
    preview = client.post(
        "/api/config/datasets/preview",
        json={
            "base_hash": _base(engine),
            "original": "cld_a",
            "name": "cld_b",
            "sample": "cld",
        },
    ).json()
    r = client.post(
        "/api/config/commit",
        json={
            "new_text": preview["new_text"],
            "base_hash": preview["base_hash"],
            "renames": {"cld_a": "something_else"},
        },
    )
    assert r.status_code == 400
    assert "cld_a" in engine.config.datasets  # nothing written

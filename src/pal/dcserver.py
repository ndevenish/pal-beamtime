"""A DCServer-compatible API, so ssx-live can read pal as if it were ISPyB.

Implements the subset of endpoints ssx-live calls. Field names follow the
DCServer wire format exactly (a mix of camelCase and snake_case); the contract
test in ssx-live deserialises fixtures written from these functions.

Mapping: session = the visit; data collection (dcid) = run number;
collection group = the same run; samples, crystals and proteins = config samples.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from .config import Config
from .db import Database

SESSION_ID = 1


def _ts(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.datetime.fromtimestamp(value).strftime("%Y-%m-%dT%H:%M:%S")


def sample_ids(config: Config) -> dict[str, int]:
    return {key: i + 1 for i, key in enumerate(sorted(config.samples))}


def protein_json(config: Config, key: str, *, with_crystals: bool) -> dict[str, Any]:
    sample = config.samples[key]
    ident = sample_ids(config)[key]
    return {
        "proteinId": ident,
        "proposal": config.visit.name,
        "name": sample.name,
        "acronym": key,
        "pdbCount": 1 if sample.pdb else 0,
        "crystals": [crystal_json(config, key, with_protein=False)]
        if with_crystals
        else None,
    }


def crystal_json(
    config: Config, key: str, *, with_protein: bool = True
) -> dict[str, Any]:
    sample = config.samples[key]
    a, b, c, alpha, beta, gamma = sample.unit_cell
    return {
        "crystalId": sample_ids(config)[key],
        "name": sample.name,
        "spaceGroup": sample.space_group,
        "morphology": None,
        "color": None,
        "size_X": None,
        "size_Y": None,
        "size_Z": None,
        "cell_a": a,
        "cell_b": b,
        "cell_c": c,
        "cell_alpha": alpha,
        "cell_beta": beta,
        "cell_gamma": gamma,
        "comments": None,
        "sampleCount": 1,
        "dataCollectionCount": None,
        "protein": protein_json(config, key, with_crystals=False)
        if with_protein
        else None,
    }


def blsample_json(config: Config, key: str) -> dict[str, Any]:
    return {
        "blSampleId": sample_ids(config)[key],
        "name": config.samples[key].name,
        "crystal": crystal_json(config, key),
    }


def session_json(config: Config, db: Database) -> dict[str, Any]:
    runs = db.runs()
    last = max((r["ready_at"] or r["first_seen"] for r in runs), default=None)
    return {
        "sessionId": SESSION_ID,
        "beamlineName": config.features.beamline,
        "visitName": config.visit.name,
        "startDate": config.visit.start,
        "endDate": config.visit.end,
        "collectionCount": len(runs),
        "lastCollectionTime": _ts(last),
    }


def collection_json(config: Config, db: Database, row: dict) -> dict[str, Any]:
    run = row["run"]
    files = [
        f for f in db.files(run) if config.detectors[f["detector"]].role == "process"
    ]
    process = [n for n, d in config.detectors.items() if d.role == "process"]
    image_dir = (
        Path(files[0]["path"]).parent
        if files
        else (config.detector_path(process[0]) if process else config.visit.raw_path())
        / f"{run:07d}"
    )
    template = None
    if files:
        raw = Path(files[0]["path"])
        nxs = raw.with_suffix(".nxs")
        template = nxs.name if nxs.is_file() else raw.name
    sample_key = row.get("sample")
    start = _ts(row["first_seen"])
    end = _ts(row["ready_at"])
    return {
        "dataCollectionId": run,
        "visit": config.visit.name,
        "imageDirectory": str(image_dir),
        "fileTemplate": template,
        "imagePrefix": None,
        "startTime": start,
        "endTime": end,
        "numberOfImages": row.get("n_frames"),
        "startImageNumber": 1,
        "exposureTime": None,
        "runStatus": "DataCollection Successful"
        if row["ready_at"]
        else "Data Collection In Progress",
        "group": {
            "dataCollectionGroupId": run,
            "visit": config.visit.name,
            "experimentType": config.features.experiment_type,
            "startTime": start,
            "endTime": end,
        },
        "sample": blsample_json(config, sample_key)
        if sample_key in config.samples
        else None,
    }


def build_router(get_config: Callable[[], Config], db: Database) -> APIRouter:
    router = APIRouter()

    def check_visit(visit: str) -> None:
        if visit.lower() != get_config().visit.name.lower():
            raise HTTPException(404, f"Unknown visit {visit}")

    @router.get("/visit/current")
    def current() -> list[dict]:
        return [session_json(get_config(), db)]

    @router.get("/visit/serial")
    def serial() -> list[dict]:
        return [session_json(get_config(), db)]

    @router.get("/visit/{visit}")
    def visit(visit: str) -> dict:
        check_visit(visit)
        return session_json(get_config(), db)

    @router.get("/visit/{visit}/dc")
    def collections(visit: str, include: str | None = None) -> list[dict]:
        check_visit(visit)
        return [collection_json(get_config(), db, row) for row in db.runs()]

    @router.get("/visit/{visit}/proteins")
    def proteins(visit: str) -> list[dict]:
        check_visit(visit)
        return [
            protein_json(get_config(), key, with_crystals=True)
            for key in sorted(get_config().samples)
        ]

    @router.get("/dc/{dcid}")
    def collection(dcid: int, include: str | None = None) -> dict:
        row = db.run(dcid)
        if row is None:
            raise HTTPException(404, f"Unknown data collection {dcid}")
        return collection_json(get_config(), db, row)

    def _set_sample(run: int, body: dict) -> dict:
        config = get_config()
        if db.run(run) is None:
            raise HTTPException(404, f"Unknown data collection {run}")
        if config.server.runs_locked:
            raise HTTPException(409, "The runs are locked: their samples can't change")
        by_id = {v: k for k, v in sample_ids(config).items()}
        key = by_id.get(int(body.get("blSampleId", -1)))
        if key is None:
            raise HTTPException(400, "Unknown blSampleId")
        db.annotate([run], {"sample": key}, who="ssx-live")
        return {"dataCollectionId": run, "blSampleId": sample_ids(config)[key]}

    @router.patch("/dc/{dcid}")
    def set_collection_sample(dcid: int, body: dict = Body(...)) -> dict:  # noqa: B008
        return _set_sample(dcid, body)

    @router.patch("/dcg/{dcgid}")
    def set_group_sample(dcgid: int, body: dict = Body(...)) -> dict:  # noqa: B008
        return _set_sample(dcgid, body)

    return router


def build_expeye_router(get_config: Callable[[], Config]) -> APIRouter:
    """The one Expeye call ssx-live's sample picker needs.

    ssx-live assigns a sample by creating a BLSample for the chosen crystal,
    then linking it through the DCServer. Here every crystal already has a
    sample with the same id, so creating one just returns it. New proteins
    and crystals belong in pal's config, so those calls are refused."""
    router = APIRouter()

    @router.post("/samples")
    def create_sample(body: dict = Body(...)) -> dict:  # noqa: B008
        config = get_config()
        by_id = {v: k for k, v in sample_ids(config).items()}
        key = by_id.get(int(body.get("crystalId", -1)))
        if key is None:
            raise HTTPException(400, "Unknown crystalId")
        return {
            "blSampleId": sample_ids(config)[key],
            "name": body.get("name") or config.samples[key].name,
            "crystalId": sample_ids(config)[key],
        }

    @router.post("/{rest:path}")
    def refuse(rest: str) -> dict:
        raise HTTPException(
            501,
            "Proteins and crystals are defined in pal's config file, not via ssx-live",
        )

    return router

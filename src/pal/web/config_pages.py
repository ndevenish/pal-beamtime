"""Web pages that edit the config file: samples, datasets, geometry and mask
tables, approaches, and the raw YAML.

Every edit goes through the same steps: the form builds an edit, the edit is
previewed (validated, diffed, and its effect on results shown), and only the
preview's Save button writes the file. Bad input re-renders the form with the
error and what was typed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ..approaches import BUILTIN_APPROACHES
from ..config import STAGES, DatasetRule
from ..config_edit import (
    ConflictError,
    EditError,
    Proposal,
    approach_usage,
    delete_approach,
    delete_entry,
    load_doc,
    sample_usage,
    set_approach,
    set_current_approach,
    set_dataset,
    set_range_table,
    set_sample,
    split_list,
    split_ranges,
)
from ..crystal import check_symmetry
from ..ranges import RangeMap, compress_runs

if TYPE_CHECKING:
    from .app import Engine

Render = Callable[..., HTMLResponse]


def register(
    app: FastAPI, engine: Engine, render: Render, who: Callable[..., str]
) -> None:
    def base_hash() -> str:
        return engine.editor.read()[1]

    def form_dict(form: Any) -> dict[str, str]:
        return {k: str(v) for k, v in form.items()}

    def preview(
        request: Request,
        change: Any,
        message: str,
        return_to: str,
        form: dict[str, str],
        on_error: Callable[[str | list[str], dict[str, str]], HTMLResponse],
    ) -> HTMLResponse:
        try:
            proposal = engine.editor.propose(
                change, form.get("base_hash"), message, current=engine.config
            )
        except EditError as e:
            return on_error(e.problems, form)
        except ConflictError as e:
            return on_error(str(e), form)
        return render_preview(request, proposal, return_to)

    def render_preview(
        request: Request, proposal: Proposal, return_to: str
    ) -> HTMLResponse:
        return render(
            request,
            "config_preview.html",
            proposal=proposal,
            impact=proposal.impact,
            diff=proposal.diff(),
            return_to=return_to,
        )

    def failed(response: HTMLResponse) -> HTMLResponse:
        response.status_code = 400
        return response

    def saved_banner(request: Request) -> list[str]:
        return ["Saved."] if request.query_params.get("saved") else []

    # Saving a previewed change

    @app.post("/config/commit")
    async def commit(request: Request):
        form = form_dict(await request.form())
        return_to = form.get("return_to") or "/config"
        if not return_to.startswith("/config"):
            return_to = "/config"
        try:
            engine.editor.commit(
                form["new_text"],
                form["base_hash"],
                who(request, form.get("who", "").strip()),
                form.get("message") or "Config edit",
            )
        except ConflictError as e:
            return failed(
                render(request, "config_message.html", error=str(e), back=return_to)
            )
        except EditError as e:
            return failed(
                render(
                    request,
                    "config_message.html",
                    error="; ".join(e.problems),
                    back=return_to,
                )
            )
        engine.maybe_reload(force=True)
        engine.invalidate()
        return RedirectResponse(f"{return_to}?saved=1", status_code=303)

    @app.get("/config/history", response_class=HTMLResponse)
    def history(request: Request):
        return render(
            request, "config_history.html", edits=engine.db.config_edits(limit=200)
        )

    # Samples

    def samples_page(
        request: Request,
        error: str | list[str] | None = None,
        draft: dict[str, str] | None = None,
    ) -> HTMLResponse:
        cfg = engine.config
        rows = []
        for key, sample in cfg.samples.items():
            rows.append(
                {
                    "key": key,
                    "sample": sample,
                    "usage": sample_usage(cfg, engine.db, key),
                    "problems": check_symmetry(sample.space_group, sample.unit_cell)
                    + [
                        f"{attr} not found"
                        for attr in ("pdb", "mtz")
                        if getattr(sample, attr) and not getattr(sample, attr).is_file()
                    ],
                }
            )
        return render(
            request,
            "config_samples.html",
            rows=rows,
            base_hash=base_hash(),
            error=[error] if isinstance(error, str) else error,
            draft=draft or {},
            banner_extra=saved_banner(request),
        )

    @app.get("/config/samples", response_class=HTMLResponse)
    def samples_get(request: Request):
        return samples_page(request)

    @app.post("/config/samples", response_class=HTMLResponse)
    async def samples_post(request: Request):
        form = form_dict(await request.form())
        original = form.get("original") or None
        key = form.get("key", "").strip()

        def on_error(error, draft):
            return failed(samples_page(request, error, draft))

        if original and original != key:
            usage = sample_usage(engine.config, engine.db, original)
            if usage["runs"] or usage["datasets"]:
                return on_error(
                    f"Sample {original!r} is in use ({_usage_text(usage)}), "
                    "so it can't be renamed. Change its name field instead.",
                    form,
                )
        try:
            edit = set_sample(
                key,
                {f: form.get(f, "").strip() or None for f in _SAMPLE_FORM},
                original,
            )
        except EditError as e:
            return on_error(e.problems, form)
        verb = "Add" if not original else ("Rename" if original != key else "Edit")
        message = f"{verb} sample {key}" + (
            f" (was {original})" if original and original != key else ""
        )
        return preview(request, edit, message, "/config/samples", form, on_error)

    @app.post("/config/samples/delete", response_class=HTMLResponse)
    async def samples_delete(request: Request):
        form = form_dict(await request.form())
        key = form.get("key", "")

        def on_error(error, draft):
            return failed(samples_page(request, error))

        usage = sample_usage(engine.config, engine.db, key)
        if usage["runs"] or usage["datasets"]:
            return on_error(
                f"Sample {key!r} is in use ({_usage_text(usage)}): "
                "reassign those runs and datasets first.",
                form,
            )
        return preview(
            request,
            delete_entry("samples", key),
            f"Delete sample {key}",
            "/config/samples",
            form,
            on_error,
        )

    # Datasets

    def known_values() -> dict[str, list[str]]:
        anns = engine.db.annotations().values()
        return {
            "conditions": sorted({a["condition"] for a in anns if a.get("condition")}),
            "chips": sorted({a["chip"] for a in anns if a.get("chip")}),
            "tags": sorted({t for a in anns for t in (a.get("tags") or [])}),
        }

    def match_summary(rule: DatasetRule) -> dict[str, Any]:
        matched, confirmed = [], []
        for row in engine.db.runs():
            if row["bad"]:
                continue
            ann = {k: row.get(k) for k in ("sample", "chip", "condition", "tags")}
            if rule.matches(row["run"], ann):
                matched.append(row["run"])
                if row["confirmed_at"] is not None:
                    confirmed.append(row["run"])
        return {
            "n": len(matched),
            "n_confirmed": len(confirmed),
            "runs": compress_runs(matched),
            "unconfirmed": compress_runs(set(matched) - set(confirmed)),
        }

    def datasets_page(
        request: Request,
        error: str | list[str] | None = None,
        draft: dict[str, str] | None = None,
    ) -> HTMLResponse:
        cfg = engine.config
        rows = [
            {"name": name, "rule": rule, "match": match_summary(rule)}
            for name, rule in cfg.datasets.items()
        ]
        return render(
            request,
            "config_datasets.html",
            rows=rows,
            base_hash=base_hash(),
            known=known_values(),
            reduce_approaches=sorted(cfg.approaches["reduce"].available),
            error=[error] if isinstance(error, str) else error,
            draft=draft or {},
            banner_extra=saved_banner(request),
        )

    def dataset_values(form: dict[str, str]) -> dict[str, Any]:
        return {
            "sample": form.get("sample") or None,
            "condition": form.get("condition", "").strip() or None,
            "chips": split_list(form.get("chips")) or None,
            "runs": form.get("runs", "").strip() or None,
            "tags": split_list(form.get("tags")) or None,
            "approach": form.get("approach") or None,
        }

    @app.get("/config/datasets", response_class=HTMLResponse)
    def datasets_get(request: Request):
        return datasets_page(request)

    @app.post("/config/datasets/match", response_class=HTMLResponse)
    async def datasets_match(request: Request):
        form = form_dict(await request.form())
        try:
            rule = DatasetRule(**dataset_values(form))
        except Exception as e:  # noqa: BLE001
            return HTMLResponse(f'<span class="err">{_escape(str(e))}</span>')
        if not any(v for k, v in rule.model_dump().items() if k != "approach"):
            return HTMLResponse(
                '<span class="muted">Matches every run: add a rule.</span>'
            )
        m = match_summary(rule)
        text = f"{m['n']} runs match ({m['n_confirmed']} confirmed)"
        if m["runs"]:
            text += f": {m['runs']}"
        return HTMLResponse(f'<span class="muted">{_escape(text)}</span>')

    @app.post("/config/datasets", response_class=HTMLResponse)
    async def datasets_post(request: Request):
        form = form_dict(await request.form())
        original = form.get("original") or None
        name = form.get("name", "").strip()

        def on_error(error, draft):
            return failed(datasets_page(request, error, draft))

        try:
            edit = set_dataset(name, dataset_values(form), original)
        except EditError as e:
            return on_error(e.problems, form)
        verb = "Add" if not original else ("Rename" if original != name else "Edit")
        message = f"{verb} dataset {name}" + (
            f" (was {original})" if original and original != name else ""
        )
        return preview(request, edit, message, "/config/datasets", form, on_error)

    @app.post("/config/datasets/delete", response_class=HTMLResponse)
    async def datasets_delete(request: Request):
        form = form_dict(await request.form())
        name = form.get("name", "")
        return preview(
            request,
            delete_entry("datasets", name),
            f"Delete dataset {name}",
            "/config/datasets",
            form,
            lambda error, draft: failed(datasets_page(request, error)),
        )

    # Geometry and mask

    def ranges_page(
        request: Request,
        kind: str,
        error: str | list[str] | None = None,
        draft_rows: list[tuple[str, str]] | None = None,
        draft: dict[str, str] | None = None,
    ) -> HTMLResponse:
        cfg = engine.config
        table = getattr(cfg, kind)
        seen = [r["run"] for r in engine.db.runs()]
        rmap = RangeMap(table)
        rows = []
        for rng, path in rmap.items():
            covered = [r for r in seen if r in rng]
            rows.append(
                {
                    "range": str(rng),
                    "path": str(path),
                    "exists": path.is_file(),
                    "covered": len(covered),
                }
            )
        uncovered = [r for r in seen if rmap.get(r) is None] if len(rmap) else []
        edit_rows = draft_rows or [(r["range"], r["path"]) for r in rows]
        return render(
            request,
            "config_ranges.html",
            kind=kind,
            rows=rows,
            edit_rows=[*edit_rows, ("", ""), ("", ""), ("", "")],
            uncovered=compress_runs(uncovered),
            n_uncovered=len(uncovered),
            last_run=max(seen) if seen else None,
            base_hash=base_hash(),
            error=[error] if isinstance(error, str) else error,
            draft=draft or {},
            banner_extra=saved_banner(request),
        )

    def check_kind(kind: str) -> str:
        if kind not in ("geometry", "mask"):
            raise HTTPException(404)
        return kind

    @app.get("/config/ranges/{kind}", response_class=HTMLResponse)
    def ranges_get(request: Request, kind: str):
        return ranges_page(request, check_kind(kind))

    @app.post("/config/ranges/{kind}", response_class=HTMLResponse)
    async def ranges_post(request: Request, kind: str):
        check_kind(kind)
        raw = await request.form()
        form = form_dict(raw)
        rows = list(
            zip(
                [str(v) for v in raw.getlist("range")],
                [str(v) for v in raw.getlist("path")],
                strict=False,
            )
        )

        def on_error(error, draft):
            return failed(ranges_page(request, kind, error, rows))

        try:
            edit = set_range_table(kind, rows)
        except EditError as e:
            return on_error(e.problems, form)
        return preview(
            request,
            edit,
            f"Edit {kind} table",
            f"/config/ranges/{kind}",
            form,
            on_error,
        )

    @app.post("/config/ranges/{kind}/split", response_class=HTMLResponse)
    async def ranges_split(request: Request, kind: str):
        check_kind(kind)
        form = form_dict(await request.form())

        def on_error(error, draft):
            return failed(ranges_page(request, kind, error, draft=draft))

        try:
            start = int(form.get("start", ""))
            end = int(form["end"]) if form.get("end", "").strip() else None
            if end is not None and end < start:
                raise ValueError("end before start")
        except ValueError as e:
            return on_error(f"Runs: {e}", form)
        path = form.get("path", "").strip()
        if not path:
            return on_error("A file is needed", form)
        current = [(k, str(v)) for k, v in getattr(engine.config, kind).items()]
        try:
            edit = set_range_table(kind, split_ranges(current, start, end, path))
        except EditError as e:
            return on_error(e.problems, form)
        span = f"{start}-{end}" if end is not None else f"{start} onwards"
        return preview(
            request,
            edit,
            f"Use {path} as {kind} for runs {span}",
            f"/config/ranges/{kind}",
            form,
            on_error,
        )

    # Approaches

    def approaches_page(
        request: Request,
        error: str | list[str] | None = None,
        draft: dict[str, str] | None = None,
    ) -> HTMLResponse:
        cfg = engine.config
        text, _ = engine.editor.read()
        try:
            doc = load_doc(text)
            in_file = {
                stage: set(
                    ((doc.get("approaches") or {}).get(stage) or {}).get("available")
                    or {}
                )
                for stage in STAGES
            }
        except Exception:  # noqa: BLE001
            in_file = {stage: set() for stage in STAGES}
        stages = []
        for stage in STAGES:
            sa = cfg.approaches[stage]
            items = []
            for name, approach in sa.available.items():
                items.append(
                    {
                        "name": name,
                        "approach": approach,
                        "in_file": name in in_file[stage],
                        "builtin": name in BUILTIN_APPROACHES.get(stage, {}),
                        "own_script": name in in_file[stage]
                        and approach.extends is None,
                        "params_yaml": yaml.safe_dump(
                            approach.params, default_flow_style=False
                        ).strip()
                        if approach.params
                        else "",
                        "usage": approach_usage(cfg, engine.db, stage, name),
                    }
                )
            stages.append({"stage": stage, "current": sa.current, "items": items})
        return render(
            request,
            "config_approaches.html",
            stages=stages,
            base_hash=base_hash(),
            error=[error] if isinstance(error, str) else error,
            draft=draft or {},
            banner_extra=saved_banner(request),
        )

    @app.get("/config/approaches", response_class=HTMLResponse)
    def approaches_get(request: Request):
        return approaches_page(request)

    @app.post("/config/approaches/current", response_class=HTMLResponse)
    async def approaches_current(request: Request):
        form = form_dict(await request.form())
        stage, name = form.get("stage", ""), form.get("name", "")

        def on_error(error, draft):
            return failed(approaches_page(request, error, draft))

        if stage not in STAGES or name not in engine.config.approaches[stage].available:
            return on_error(f"Unknown {stage} approach {name!r}", form)
        return preview(
            request,
            set_current_approach(stage, name),
            f"Make {name} the current {stage} approach",
            "/config/approaches",
            form,
            on_error,
        )

    @app.post("/config/approaches/save", response_class=HTMLResponse)
    async def approaches_save(request: Request):
        form = form_dict(await request.form())
        stage = form.get("stage", "")
        original = form.get("original") or None
        name = form.get("name", "").strip()

        def on_error(error, draft):
            return failed(approaches_page(request, error, draft))

        try:
            params = yaml.safe_load(form.get("params") or "") or {}
        except yaml.YAMLError as e:
            return on_error(f"Params are not valid YAML: {e}", form)
        if not isinstance(params, dict):
            return on_error("Params must be a mapping, e.g. `nproc: 16`", form)
        values: dict[str, Any] = {"params": params}
        if "extends" in form:
            values["extends"] = form.get("extends") or None
        repeat = form.get("series_repeat", "").strip()
        try:
            values["series_repeat"] = int(repeat) if repeat else None
        except ValueError:
            return on_error("Series repeat must be a whole number", form)
        values["group_labels"] = split_list(form.get("group_labels")) or None
        if original is None and not values.get("extends"):
            return on_error("A new approach must extend an existing one", form)
        if original is not None and original != name:
            usage = approach_usage(engine.config, engine.db, stage, original)
            if usage["jobs"] or usage["datasets"]:
                return on_error(
                    f"{original!r} has results or is used by datasets, so it can't "
                    "be renamed. Make a new approach instead.",
                    form,
                )
        try:
            edit = set_approach(stage, name, values, original)
        except EditError as e:
            return on_error(e.problems, form)
        edits = [edit]
        if form.get("make_current"):
            edits.append(set_current_approach(stage, name))

        def combined(doc):
            for e in edits:
                e(doc)

        verb = "Add" if original is None else "Edit"
        message = f"{verb} {stage} approach {name}" + (
            " and make it current" if form.get("make_current") else ""
        )
        return preview(request, combined, message, "/config/approaches", form, on_error)

    @app.post("/config/approaches/delete", response_class=HTMLResponse)
    async def approaches_delete(request: Request):
        form = form_dict(await request.form())
        stage, name = form.get("stage", ""), form.get("name", "")

        def on_error(error, draft):
            return failed(approaches_page(request, error))

        if stage not in STAGES:
            return on_error(f"Unknown stage {stage!r}", form)
        usage = approach_usage(engine.config, engine.db, stage, name)
        if usage["datasets"]:
            return on_error(
                f"{name!r} is used by datasets {', '.join(usage['datasets'])}", form
            )
        return preview(
            request,
            delete_approach(stage, name),
            f"Delete {stage} approach {name}",
            "/config/approaches",
            form,
            on_error,
        )

    # Raw YAML

    def raw_page(
        request: Request, error: str | list[str] | None = None, text: str | None = None
    ) -> HTMLResponse:
        current, hash_ = engine.editor.read()
        return render(
            request,
            "config_raw.html",
            text=current if text is None else text,
            base_hash=hash_,
            error=[error] if isinstance(error, str) else error,
            banner_extra=saved_banner(request),
        )

    @app.get("/config/raw", response_class=HTMLResponse)
    def raw_get(request: Request):
        return raw_page(request)

    @app.post("/config/raw", response_class=HTMLResponse)
    async def raw_post(request: Request):
        form = form_dict(await request.form())
        text = form.get("text", "")
        return preview(
            request,
            text,
            form.get("message") or "Edit config file",
            "/config/raw",
            form,
            lambda error, draft: failed(raw_page(request, error, text)),
        )


_SAMPLE_FORM = ("name", "space_group", "unit_cell", "pdb", "mtz", "pdb_code")


def _usage_text(usage: dict[str, list]) -> str:
    parts = []
    if usage["runs"]:
        parts.append(f"runs {compress_runs(usage['runs'])}")
    if usage["datasets"]:
        parts.append(f"datasets {', '.join(usage['datasets'])}")
    return "; ".join(parts)


def _escape(text: str) -> str:
    import html

    return html.escape(text)

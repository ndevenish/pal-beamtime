import subprocess

import pytest
from pydantic import ValidationError

from pal.config import DEFAULT_REQUEST_MEMORY
from pal.jobs import CondorBackend


def _with_condor(factory, **condor):
    return factory.write(backend={"kind": "condor", "condor": condor})


@pytest.mark.parametrize(
    "value, expected",
    [
        ("20000M", "20000M"),
        ("20G", "20G"),
        ("20GB", "20GB"),
        ("1.5g", "1.5g"),
        (20000, "20000"),
    ],
)
def test_request_memory_accepts_condor_units(factory, value, expected):
    _with_condor(factory, request_memory=value)
    assert factory.load().backend.condor.memory_for("integrate") == expected


@pytest.mark.parametrize("value", ["20GiB", "20 gigs", "0", "-5G", "", True, [20]])
def test_request_memory_rejects_what_condor_would(factory, value):
    _with_condor(factory, request_memory=value)
    with pytest.raises(ValidationError, match="request_memory"):
        factory.load()


def test_request_memory_per_stage(factory):
    _with_condor(factory, request_memory={"reduce": "64G", "integrate": "16G"})
    condor = factory.load().backend.condor
    assert condor.memory_for("reduce") == "64G"
    assert condor.memory_for("integrate") == "16G"
    assert condor.memory_for("downstream") == DEFAULT_REQUEST_MEMORY


def test_request_memory_per_stage_checks_keys_and_values(factory):
    _with_condor(factory, request_memory={"reduse": "64G"})
    with pytest.raises(ValidationError):
        factory.load()
    _with_condor(factory, request_memory={"reduce": "64GiB"})
    with pytest.raises(ValidationError, match="request_memory"):
        factory.load()


def test_submit_writes_stage_memory(factory, tmp_path, monkeypatch):
    _with_condor(factory, request_memory={"reduce": "64G"})
    backend = CondorBackend(factory.load())

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="7.0 - 7.0\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    for stage, expected in [("reduce", "64G"), ("integrate", DEFAULT_REQUEST_MEMORY)]:
        workdir = tmp_path / stage
        workdir.mkdir()
        backend.submit({"stage": stage, "target": "run:1"}, workdir)
        sub = (workdir / "job.sub").read_text()
        assert f"request_memory = {expected}\n" in sub
        # Jobs don't inherit the server's shell environment
        assert "getenv = False\n" in sub


def test_extra_overrides_getenv(factory, tmp_path, monkeypatch):
    _with_condor(factory, extra={"getenv": "True"})
    backend = CondorBackend(factory.load())
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout="7.0\n"),
    )
    backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    sub = (tmp_path / "job.sub").read_text()
    assert "getenv = True\n" in sub and "getenv = False" not in sub


def test_avoid_hosts_in_requirements(factory, tmp_path, monkeypatch):
    _with_condor(
        factory,
        avoid_hosts=["pal-wn1005", "node7.example.org"],
        extra={"requirements": 'OpSys == "LINUX"'},
    )
    backend = CondorBackend(factory.load())
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout="7.0\n"),
    )
    backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    sub = (tmp_path / "job.sub").read_text()
    assert (
        'requirements = (OpSys == "LINUX") && !regexp("^pal-wn1005([.]|$)", Machine)'
        ' && !regexp("^node7[.]example[.]org([.]|$)", Machine)\n'
    ) in sub


def test_avoid_hosts_checks_names(factory):
    _with_condor(factory, avoid_hosts=['x") || true || ("'])
    with pytest.raises(ValidationError, match="host"):
        factory.load()

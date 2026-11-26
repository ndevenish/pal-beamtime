import pytest
from pydantic import ValidationError

from pal.config import Config, load_config
from pal.ranges import RangeMap, RunRange, expand_closed, parse_run_list


def test_parse_ranges():
    assert RunRange.parse("5") == RunRange(5, 5)
    assert RunRange.parse("3-7") == RunRange(3, 7)
    assert RunRange.parse("2000-") == RunRange(2000, None)
    assert 2500 in RunRange.parse("2000-")
    assert 1999 not in RunRange.parse("2000-")
    with pytest.raises(ValueError):
        RunRange.parse("7-3")
    with pytest.raises(ValueError):
        RunRange.parse("abc")


def test_range_list_and_expand():
    assert [str(r) for r in parse_run_list("1-3, 9,20-")] == ["1-3", "9", "20-"]
    assert expand_closed("1-3,9") == [1, 2, 3, 9]
    with pytest.raises(ValueError):
        expand_closed("5-")


def test_range_map_rejects_overlaps():
    rm = RangeMap({"1": "a", "2-12": "b", "13-": "c"})
    assert rm.get(1) == "a"
    assert rm.get(12) == "b"
    assert rm.get(99999) == "c"
    assert RangeMap({"5-9": "x"}).get(4) is None
    with pytest.raises(ValueError, match="overlaps"):
        RangeMap({"1-10": "a", "10-20": "b"})
    with pytest.raises(ValueError, match="overlaps"):
        RangeMap({"1-": "a", "500": "b"})


def test_config_loads_with_builtin_approaches(factory):
    config = factory.load()
    assert config.approaches["integrate"].current == "default-v1"
    assert "split-odd-even-v1" in config.approaches["reduce"].available
    _, split = config.approach("reduce", "split-odd-even-v1")
    assert split.product_labels() == ["all", "odd", "even"]
    # 3-value cell shorthand is expanded
    assert config.samples["ctxm"].unit_cell == [44.9, 45.4, 117.6, 90.0, 90.0, 90.0]


def test_config_rejects_overlapping_geometry(factory):
    factory.write(geometry={"1-10": "/a.expt", "5-": "/b.expt"})
    with pytest.raises(ValidationError, match="overlaps"):
        factory.load()


def test_config_rejects_unknown_dataset_sample(factory):
    factory.write(datasets={"x": {"sample": "nope"}})
    with pytest.raises(ValidationError, match="unknown sample"):
        factory.load()


def test_config_rejects_unknown_current_approach(factory):
    factory.write(approaches={"integrate": {"current": "missing"}})
    with pytest.raises(ValidationError, match="not defined"):
        factory.load()


def test_config_rejects_typos(factory):
    data = dict(factory.data)
    data["visit"] = {**data["visit"], "raw_dta": "x"}
    with pytest.raises(ValidationError):
        Config(**data)


def test_approach_fingerprint_tracks_any_change(factory):
    config = factory.load()
    _, a = config.approach("integrate")
    factory.write(
        approaches={
            "integrate": {
                "current": "tuned",
                "available": {
                    "tuned": {"script": a.script, "params": {"extra_args": ["x=1"]}}
                },
            }
        }
    )
    _, b = factory.load().approach("integrate")
    assert a.fingerprint() != b.fingerprint()


def test_example_config_is_valid(tmp_path):
    from pathlib import Path

    import pal

    text = (Path(pal.__file__).parent / "example_config.yaml").read_text()
    (tmp_path / "pal.yaml").write_text(text)
    config = load_config(tmp_path / "pal.yaml")
    assert config.detectors["jungfrau"].role == "track"


def test_rabbitmq_url_kept_out_of_logs(tmp_path):
    from pal.config import RabbitMQConfig

    inline = RabbitMQConfig(url="amqp://pal:hunter2@host/")  # type: ignore[arg-type]
    assert "hunter2" not in repr(inline) and "hunter2" not in str(inline)
    assert inline.amqp_url() == "amqp://pal:hunter2@host/"

    secret = tmp_path / "amqp"
    secret.write_text("amqp://pal:hunter2@host/\n")
    assert RabbitMQConfig(url_file=secret).amqp_url() == "amqp://pal:hunter2@host/"

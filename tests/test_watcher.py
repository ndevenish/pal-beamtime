from pathlib import Path

from pal.synthetic import mark_still_writing, write_partial_copy, write_rayonix_h5
from pal.watcher import Watcher, check_rayonix_h5, hdf5_write_state


def test_run_needs_stability_and_a_later_run(factory, db, clock):
    # Without the content check, only stat: the newest run waits longer
    factory.write(readiness={**factory.data["readiness"], "content_check": False})
    config = factory.load()
    watcher = Watcher(config, db, clock=clock)
    factory.add_run(1)
    watcher.scan()
    assert db.run(1)["ready_at"] is None

    clock.advance(20)  # stable, but no later run and not stable for long
    watcher.scan()
    assert db.run(1)["ready_at"] is None

    factory.add_run(2)
    watcher.scan()
    assert db.run(1)["ready_at"] is not None
    # Run 2 is the newest: it needs lone_stable_seconds
    assert db.run(2)["ready_at"] is None
    clock.advance(150)
    watcher.scan()
    assert db.run(2)["ready_at"] is not None


def test_closed_rayonix_file_needs_no_later_run(factory, db, clock):
    config = factory.load()
    watcher = Watcher(config, db, clock=clock)
    factory.add_run(1)
    watcher.scan()
    assert db.run(1)["ready_at"] is None
    clock.advance(20)
    watcher.scan()
    # The superblock says the writer closed it: no lone_stable_seconds wait
    run1 = db.run(1)
    assert run1["ready_at"] is not None and run1["n_frames"] == 3


def test_mid_write_snapshot_is_not_ready(factory, db, clock):
    """rsync copied the file while the detector was still writing it: complete
    size for its contents, stable, but the superblock still says open."""
    config = factory.load()
    watcher = Watcher(config, db, clock=clock)
    path = factory.add_run(1, writing=True)
    assert "open for writing" in (hdf5_write_state(path) or "")
    factory.add_run(2)
    watcher.scan()
    clock.advance(1000)
    watcher.scan()
    assert db.run(1)["ready_at"] is None
    assert "open for writing" in db.files(1)[0]["check_error"]

    # The next sync replaces it with the finished file
    write_rayonix_h5(path, 1, n_frames=3)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    assert db.run(1)["ready_at"] is not None


def test_growing_file_is_not_ready(factory, db, clock, tmp_path):
    config = factory.load()
    watcher = Watcher(config, db, clock=clock)
    full = write_rayonix_h5(tmp_path / "full.h5", 1, n_frames=5)
    target = config.visit.raw_path() / "0000001" / "0000001.h5"
    write_partial_copy(full, target, 0.5)
    factory.add_run(2)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    row = db.files(1)[0]
    # Stable by stat, but the superblock's end of file is past the end
    assert row["ready_at"] is None
    assert "end of file" in row["check_error"]

    # The transfer completes: the size changes, so it must settle again
    target.write_bytes(full.read_bytes())
    watcher.scan()
    assert db.run(1)["ready_at"] is None
    clock.advance(20)
    watcher.scan()
    assert db.run(1)["ready_at"] is not None


def test_change_after_ready_resets(factory, db, clock):
    config = factory.load()
    watcher = Watcher(config, db, clock=clock)
    path = factory.add_run(1)
    factory.add_run(2)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    assert db.run(1)["ready_at"] is not None
    write_rayonix_h5(path, 1, n_frames=6)
    clock.advance(1)
    watcher.scan()
    assert db.run(1)["ready_at"] is None


def test_tracked_detector_does_not_block(factory, db, clock):
    config = factory.load()
    watcher = Watcher(config, db, clock=clock)
    factory.add_run(1, jungfrau=True)
    factory.add_run(2)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    detectors = {f["detector"] for f in db.files(1)}
    assert detectors == {"rayonix", "jungfrau"}
    assert db.run(1)["ready_at"] is not None


def test_expected_frame_count(tmp_path):
    path = write_rayonix_h5(tmp_path / "r.h5", 7, n_frames=4)
    check = check_rayonix_h5(path, 7, "R{run:04d}/header/num_images")
    assert check.ok and check.n_frames == 4 and check.expected_frames == 4
    missing = check_rayonix_h5(path, 7, "R{run:04d}/header/not_there")
    assert not missing.ok


def test_detectors_in_separate_directories(factory, db, clock):
    from pal.watcher import Watcher

    config = factory.load()
    assert config.detector_path("jungfrau") == config.visit.root / "raw_data_jf"
    assert config.detector_path("rayonix") == config.visit.raw_path()
    factory.add_run(1)
    # No JUNGFRAU directory yet: the Rayonix is still found, with a warning
    found = Watcher(config, db, clock).discover()
    assert [(run, det) for _, run, det in found] == [(1, "rayonix")]
    assert any("jungfrau: data directory" in w for w in config.file_warnings())

    factory.add_run(2, jungfrau=True)
    found = Watcher(config, db, clock).discover()
    assert sorted((run, det) for _, run, det in found) == [
        (1, "rayonix"),
        (2, "jungfrau"),
        (2, "rayonix"),
    ]
    jf = next(p for p, _, det in found if det == "jungfrau")
    assert jf.is_relative_to(config.visit.root / "raw_data_jf")


def test_pal_layout_matches_only_real_files(factory, db, clock, tmp_path):
    """The directory listing from PAL (2026-11): chunks and stray files."""
    from pal.watcher import Watcher

    config = factory.load()
    raw, jf = config.visit.raw_path(), config.detector_path("jungfrau")
    for path in [
        raw / ".test.h5.swp",
        raw / "0000004" / "0000004.h5",
        raw / "0000004" / "notes.h5",
        jf / "0000004" / "0000004_JFhM05_JF0.5M05_c0.h5",
        jf / "0000004" / "0000004_JFhM05_JF0.5M05_c1.h5",
        jf / "0000004" / "0000005_JFhM05_JF0.5M05_c0.h5",  # wrong run directory
        jf / "0000004" / ".0000004_JFhM05_JF0.5M05_c0.h5.swp",
    ]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    found = Watcher(config, db, clock).discover()
    assert sorted((p.name, run, det) for p, run, det in found) == [
        ("0000004.h5", 4, "rayonix"),
        ("0000004_JFhM05_JF0.5M05_c0.h5", 4, "jungfrau"),
        ("0000004_JFhM05_JF0.5M05_c1.h5", 4, "jungfrau"),
    ]


def jungfrau_watcher(factory, db, clock) -> Watcher:
    detectors = factory.data["detectors"]
    detectors["jungfrau"]["kind"] = "jungfrau"
    factory.write(detectors=detectors)
    return Watcher(factory.load(), db, clock=clock)


def jungfrau_file(db, run: int) -> dict:
    return next(f for f in db.files(run) if f["detector"] == "jungfrau")


def test_closed_jungfrau_file_with_the_rayonix_frame_count(factory, db, clock):
    watcher = jungfrau_watcher(factory, db, clock)
    factory.add_run(1, jungfrau=True)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    # Like the Rayonix: the newest run needn't wait lone_stable_seconds
    jf = jungfrau_file(db, 1)
    assert jf["ready_at"] is not None
    assert jf["n_frames"] == 3 and jf["expected_frames"] == 3


def test_jungfrau_frame_count_tolerance(factory, db, clock):
    watcher = jungfrau_watcher(factory, db, clock)
    factory.add_run(1, n_frames=10, jungfrau=True, jungfrau_frames=8)
    factory.add_run(2, n_frames=10, jungfrau=True, jungfrau_frames=7)
    watcher.scan()
    clock.advance(1000)
    watcher.scan()
    assert jungfrau_file(db, 1)["ready_at"] is not None
    short = jungfrau_file(db, 2)
    assert short["ready_at"] is None
    assert short["check_error"] == "7 frames, but the Rayonix file has 10"


def test_jungfrau_mid_write_snapshot_is_not_ready(factory, db, clock):
    watcher = jungfrau_watcher(factory, db, clock)
    factory.add_run(1, jungfrau=True)
    factory.add_run(2)
    mark_still_writing(Path(jungfrau_file_path(factory, 1)))
    watcher.scan()
    clock.advance(1000)
    watcher.scan()
    jf = jungfrau_file(db, 1)
    assert jf["ready_at"] is None and "open for writing" in jf["check_error"]


def test_jungfrau_waits_for_the_rayonix_count(factory, db, clock):
    watcher = jungfrau_watcher(factory, db, clock)
    factory.add_run(1, jungfrau=True, writing=True)  # the Rayonix never finishes
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    jf = jungfrau_file(db, 1)
    assert jf["ready_at"] is None
    assert jf["check_error"] == "waiting for the Rayonix file's frame count"
    # ...but not for ever
    clock.advance(100)
    watcher.scan()
    jf = jungfrau_file(db, 1)
    assert jf["ready_at"] is not None and jf["expected_frames"] is None


def jungfrau_file_path(factory, run: int) -> Path:
    return (
        factory.root
        / "visit"
        / "raw_data_jf"
        / f"{run:07d}"
        / f"{run:07d}_JFhM05_JF0.5M05_c0.h5"
    )

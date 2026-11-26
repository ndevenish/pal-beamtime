from pal.synthetic import write_partial_copy, write_rayonix_h5
from pal.watcher import Watcher, check_rayonix_h5


def test_run_needs_stability_and_a_later_run(factory, db, clock):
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
    run1 = db.run(1)
    assert run1["ready_at"] is not None
    assert run1["n_frames"] == 3
    # Run 2 is the newest: it needs lone_stable_seconds
    assert db.run(2)["ready_at"] is None
    clock.advance(150)
    watcher.scan()
    assert db.run(2)["ready_at"] is not None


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
    # Stable by stat, but the content check fails on a truncated file
    assert row["ready_at"] is None
    assert row["check_error"]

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

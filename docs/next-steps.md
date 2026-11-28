# Next steps

Work found but not started. Newest first.

## Warn when quicken's beam centre disagrees with the assigned geometry (2026-11-28)

Background: `02_r435_2026-11-28.expt`, assigned to runs 435-, put the beam
centre 28 px (4.4 mm) from where it really is, and cost about two thirds of the
lattices (run 440, batch 1: 30 lattices against 90 with run 433's refined
geometry). It was not a refined geometry: 100 imported images, no crystals,
untilted, a round distance. Quicken's characterise jobs had it right all along:
its average-background estimate gave (718.3, 723.7) for every run from 435 to
527. A check comparing the two would have flagged it at run 436.

What quicken has now:

- The run-wide estimates (median of per-frame ring fits, average background,
  point symmetry) are only in `job.log` lines, `Beam centre offset (...) → (x, y)`.
- `screen.json` has the per-frame ring fits (`beam_dx`, `beam_dy`): offsets from
  the .nxs header centre, null without a fit, limited to `max_offset` (16 px).
- `output.overlays` (JSON Lines; pal doesn't request it) has the header centre
  and each frame's fit. `cells.json` has a fitted `beam_offset_px` and
  `beam_centre_px`, only when the cell search runs.

Ways to build it:

1. **Add a JSON output for the beam-centre estimates to quicken screen**
   (recommended), e.g. `output.beam=beam.json`, with a schema: the header
   centre, and per method its offset, standard error, absolute centre, or why
   it gave none. pal reads it in `jobs.screen_stats` and compares the most
   reliable estimate with the assigned geometry's centre.
2. Parse the log lines. Works on existing jobs today, but fragile.
3. The median of `screen.json`'s per-frame fits. No quicken change, but capped
   at 16 px: it read −13 px on runs 452- where the truth was −28. It would still
   warn, with the wrong number.

Notes:

- Compare absolute pixels. Quicken's offsets are relative to the centre the
  run's .nxs was made with, which changed partway through: runs 436-449 were
  made at about 718, 452- at 746. `pipeline.NexusTarget` knows which.
- Warn above about 1 px. Quicken reads about 0.2 px lower in x than DIALS
  refinement. Within a stable block both scatter by under 0.1 px, and both saw
  the real +0.65 px step at run 413.
- Prefer the average-background estimate when the offset could be over 16 px.
  Point symmetry fails with preferred orientation ("40% of the spots recur at
  the same pixels") and can land on the edge of its search range.
- Quicken gives no distance; see the refine check below.

## Occasional geometry check from finished integrate jobs

Instead of refining the geometry in every job (pedestal-refine-v1), refine now
and then from indexed solutions that already exist, and compare with the
reference:

- Input: a few hundred crystals (`batch_*/indexed.expt`/`.refl`) from a
  dataset's recent runs, starting from the run's assigned geometry. No
  spotfinding or indexing, so it takes seconds to minutes.
- Refine one shared detector, fix the beam, refine each crystal's orientation
  and cell, restrained to the dataset's cell
  (`crystal.unit_cell.restraints.tie_to_target`). Without the restraint the cell
  takes up part of a distance change: across runs 367-434 the correlation was
  −0.68, and the cell absorbed about 17% of each change.
- Compare beam centre, distance, tilt, and RMSD before and after. Update the
  `geometry:` table from the run where it changes if the beam centre moves by
  more than about 0.5 px, the distance by more than about 0.3 mm, or the RMSD
  improves by more than about 10%.
- It only sees crystals that indexed, so it finds small drifts but not a large
  error (under 02_r435 it stayed at the wrong centre with 0.30 mm RMSD). Watch
  the indexing rate, the RMSD (0.07-0.12 mm when the geometry was right) and the
  quicken check alongside it.
- In pal it could be an on-request stage like `xes_calibrate`: a page with the
  comparison and an apply-to-runs button.

## Integrate speed (measured 2026-11-28, 539 finished jobs, 3814 core-hours)

Core-hours by stage: integration 38%, indexing 35%, geometry refinement 14%
(25% of pedestal-rings-v2), spotfinding 5%, import and tail 7%.

- **Indexing runs on every image.** The hit rate is about 100% (about 190
  spots per image against `min_spots=10`). A failing image is tried with fft1d
  and then real_space_grid_search, about 3-4 core-s per image, whether or not it
  indexes. On poor runs that is about 15 min per job to index under 1% of
  images, and it took the same time with a good or a bad geometry. Options: a
  better hit threshold (quicken's hits.txt?), one indexing method, or a cheap
  pre-screen.
- **Per-run geometry refinement (pedestal-refine-v1) barely helps.** RMSDs
  improve by at most about 10%. Beam centre and tilt stay within a few
  hundredths of a pixel inside a block of runs, and only the distance moves
  (±0.4 mm, a smooth drift). Its 250-crystal target is never reached on runs
  that index poorly, so those spotfind and index the whole run twice (19 min of
  a 38 min job). Pin the geometry (`reference_geometry`) and refine once per
  block of runs through the `geometry:` table, using the check above.
- **Integration** costs about 20 core-s per indexed lattice (ellipsoid). It is
  steady, with no obvious waste, and dominates on runs that index well.
- **Resources.** CPU use is 68% of the 20 requested cores on
  pedestal-rings-v2, 82-87% on the others. Peak memory is a median of 15 GB
  (95th percentile 23 GB) against a 40 GB request; 3 jobs went over, one to
  66 GB. The 20-core request decides throughput: 27 slots on the cluster.

Scripts used: `bulk.py` (stage times from file mtimes and condor.log),
`agg.py`, `geom.py` (refined geometry per run). They were in the session
scratchpad. Rewrite them under `scripts/` if this is picked up.

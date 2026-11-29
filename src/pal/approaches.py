"""Built-in processing approaches.

An approach is a named recipe for one stage. Its script is a Jinja template
rendered into a bash job script. Changing any part of an approach changes its
fingerprint, which makes every result produced by it stale.
"""

from __future__ import annotations

# dials.import applies these after any reference geometry. `distance` is only
# set when there is none. An approach with a `pedestal` param (pedestal-v1)
# gets detector corrections: spot finding and integration then see
# (raw - pedestal) / gain, and counts outside the trusted range are masked.
# A `spotfinding_phil` param (integrate and characterise) is written verbatim
# to spotfinding.phil for spot finding, e.g. spotfinder.filter.resolution_range
# to leave out powder rings; being a param, its text is part of the fingerprint.
SPOTFINDING_PHIL = r"""
{%- if params.get("spotfinding_phil") %}
cat > spotfinding.phil <<'PAL_PHIL_EOF'
{{ params.spotfinding_phil | trim }}
PAL_PHIL_EOF
{%- endif %}"""

INTEGRATE_DEFAULT = (
    r"""
{%- if distance or "pedestal" in params %}
cat > import.phil <<EOF
{%- if distance %}
geometry.detector.distance = {{ distance }}
{%- endif %}
{%- if "pedestal" in params %}
geometry.detector.panel {
  gain = {{ params.gain }}
  pedestal = {{ params.pedestal }}
  trusted_range = {{ params.trusted_range | join(" ") }}
}
{%- endif %}
EOF
{%- endif %}"""
    + SPOTFINDING_PHIL
    + r"""
{%- if params.get("nproc") %}
NPROC={{ params.get("nproc") }}
{%- else %}
# xia2.ssx's nproc=Auto sees every core on the node, not the cores this job
# requested, so take the batch system's allocation when there is one.
NPROC="${OMP_NUM_THREADS:-}"
if [[ -z "$NPROC" && -n "${_CONDOR_JOB_AD:-}" ]]; then
    NPROC=$(awk '$1 == "RequestCpus" {print $3}' "$_CONDOR_JOB_AD")
fi
{%- endif %}
xia2.ssx \
    multiprocessing.nproc="${NPROC:-Auto}" \
{%- for image in images %}
    image="{{ image }}" \
{%- endfor %}
    space_group={{ sample.space_group }} \
    unit_cell={{ sample.unit_cell | join(",") }} \
{%- if geometry %}
    reference_geometry="{{ geometry }}" \
{%- endif %}
{%- if mask %}
    mask="{{ mask }}" \
{%- endif %}
{%- if distance or "pedestal" in params %}
    dials_import.phil=import.phil \
{%- endif %}
{%- if params.get("spotfinding_phil") %}
    spotfinding.phil=spotfinding.phil \
{%- endif %}
{%- for arg in params.get("extra_args", []) %}
    {{ arg }} \
{%- endfor %}
    steps=find_spots+index+integrate
"{{ dials_python }}" ssx_results.py . \
    --stats pal_stats.json \
{%- if hitfind_dir %}
    --hitfind-dir "{{ hitfind_dir }}" \
{%- endif %}
    --file-number-base {{ file_number_base }}
"""
)

# INTEGRATE_DEFAULT with the run's geometry only a starting point (xia2.ssx
# starting_geometry instead of reference_geometry): xia2.ssx refines the
# detector for each run, from its first crystals (250 by default), before
# processing it, which follows a sample-detector distance that changes
# between runs (at PAL, by up to ~2.5 mm, chip to chip). A separate script,
# so the approaches using INTEGRATE_DEFAULT keep their fingerprints.
INTEGRATE_REFINE = INTEGRATE_DEFAULT.replace(
    'reference_geometry="{{ geometry }}"', 'starting_geometry="{{ geometry }}"'
)
assert INTEGRATE_REFINE.count("starting_geometry=") == 1

# INTEGRATE_DEFAULT run under another DIALS: `params.module` is loaded
# first, replacing the one software.setup gave (xia2.ssx and dials.python for
# ssx_results.py both come from it). For the experimental build's quicken
# backend; its xia2.ssx options go in `extra_args` (set them in a config
# approach extending this one). A separate script, so the approaches using
# INTEGRATE_DEFAULT keep their fingerprints.
INTEGRATE_MODULE = (
    r"""
module load {{ params.module }}"""
    + INTEGRATE_DEFAULT
)

# INTEGRATE_MODULE refining the detector for each run (INTEGRATE_REFINE's
# starting_geometry). A separate script again, for the same reason.
INTEGRATE_MODULE_REFINE = INTEGRATE_MODULE.replace(
    'reference_geometry="{{ geometry }}"', 'starting_geometry="{{ geometry }}"'
)
assert INTEGRATE_MODULE_REFINE.count("starting_geometry=") == 1

REDUCE_DEFAULT = r"""
INPUTS=(
{%- for d in input_dirs %}
    {{ d }}/DataFiles/integrated*.expt {{ d }}/DataFiles/integrated*.refl
{%- endfor %}
)
mkdir -p all
(
    cd all
    xia2.ssx_reduce "${INPUTS[@]}" \
{%- if sample.pdb %}
        reference="{{ sample.pdb }}" \
{%- endif %}
{%- for arg in params.get("extra_args", []) %}
        {{ arg }} \
{%- endfor %}
        nproc={{ params.get("nproc", 8) }}
)
{%- if series_repeat %}
mkdir -p split
(
    cd split
    dials.split_still_data "${INPUTS[@]}" series_repeat={{ series_repeat }}
)
{%- for group in groups %}
mkdir -p {{ group.dir }}
(
    cd {{ group.dir }}
    xia2.ssx_reduce ../split/group_{{ group.index }}_*.expt ../split/group_{{ group.index }}_*.refl \
{%- if sample.pdb %}
        reference="{{ sample.pdb }}" \
{%- endif %}
        nproc={{ params.get("nproc", 8) }}
)
{%- endfor %}
{%- endif %}
"""

# REDUCE_DEFAULT under another DIALS, as INTEGRATE_MODULE does for integrate.
REDUCE_MODULE = (
    r"""
module load {{ params.module }}"""
    + REDUCE_DEFAULT
)

DIMPLE_DEFAULT = r"""
dimple "{{ mtz }}" "{{ sample.pdb }}" out {{ params.get("extra_args", []) | join(" ") }}
"""

CHARACTERISE_DEFAULT = (
    SPOTFINDING_PHIL
    + r"""
dials.import \
{%- for image in images %}
    "{{ image }}" \
{%- endfor %}
{%- if geometry %}
    reference_geometry="{{ geometry }}" \
{%- endif %}
{%- if mask %}
    lookup.mask="{{ mask }}" \
{%- endif %}
{%- if distance %}
    geometry.detector.distance={{ distance }} \
{%- endif %}
    convert_sequences_to_stills=True
"{{ dials_python }}" characterise.py subset imported.expt \
    --max-images {{ max_images }} -o subset.expt
dials.find_spots subset.expt nproc={{ params.get("nproc", 4) }}
{%- if params.get("spotfinding_phil") %} spotfinding.phil{% endif %}
{%- set ssx_index_args -%}
nproc={{ params.get("nproc", 4) }} min_spots={{ params.get("min_spots", 10) }}
{%- for m in params.get("methods", []) %} method={{ m }}{% endfor %}
{%- endset %}
{%- for c in candidates %}
mkdir -p "sample_{{ c.key }}"
(
    cd "sample_{{ c.key }}"
    dials.ssx_index ../subset.expt ../strong.refl \
        space_group={{ c.space_group }} \
        unit_cell={{ c.unit_cell | join(",") }} \
        {{ ssx_index_args }} \
        || { echo $? > exit_code; echo "Indexing against {{ c.key }} failed"; }
)
{%- endfor %}
{%- if index_without_cell %}
mkdir -p no_cell
(
    cd no_cell
    dials.ssx_index ../subset.expt ../strong.refl {{ ssx_index_args }} \
        || { echo $? > exit_code; echo "Indexing without a cell failed"; }
)
{%- endif %}
"{{ dials_python }}" characterise.py summarise . \
    --hit-threshold {{ params.get("min_spots", 10) }} \
{%- for c in candidates %}
    --candidate "{{ c.key }}=sample_{{ c.key }}" \
{%- endfor %}
{%- if index_without_cell %}
    --no-cell no_cell \
{%- endif %}
    --stats pal_stats.json
"""
)

# quicken screen (../quickening): screens every frame of the run, writing
# screen.json (a row per frame), hits.txt (the frames `select` passes, as
# inclusive ranges) and, given candidate cells, cells.json (which one the
# spots fit; schemas/quicken-screen-cells.v1.schema.json). pal reads these
# itself (jobs.collect_results), so the job needs no Python. `nproc` comes
# from the context when pal runs the job itself, else the batch allocation.
CHARACTERISE_QUICKEN = r"""
{%- if nproc %}
NPROC={{ nproc }}
{%- elif params.get("nproc") %}
NPROC={{ params.nproc }}
{%- else %}
NPROC="${OMP_NUM_THREADS:-}"
if [[ -z "$NPROC" && -n "${_CONDOR_JOB_AD:-}" ]]; then
    NPROC=$(awk '$1 == "RequestCpus" {print $3}' "$_CONDOR_JOB_AD")
fi
{%- endif %}
"{{ quicken }}" --version > quicken_version.txt
"{{ quicken }}" screen \
{%- for image in images %}
    "{{ image }}" \
{%- endfor %}
{%- if mask %}
    spotfinder.lookup.mask="{{ mask }}" \
{%- endif %}
{%- for c in candidates %}
    cell.candidate="{{ c.key }}: {{ c.unit_cell | join(' ') }} {{ c.space_group }}" \
{%- endfor %}
{%- if candidates %}
    output.cells=cells.json \
{%- endif %}
{%- for arg in params.get("extra_args", []) %}
    {{ arg }} \
{%- endfor %}
    select="{{ params.select }}" \
    output.selected=hits.txt \
    output.table=screen.json \
    output.print_table=None \
    ${NPROC:+--nproc "$NPROC"}
"""

XES_THREADS = r"""
{%- if params.get("nproc") %}
export RAYON_NUM_THREADS={{ params.nproc }}
{%- elif nproc %}
export RAYON_NUM_THREADS={{ nproc }}
{%- else %}
NPROC="${OMP_NUM_THREADS:-}"
if [[ -z "$NPROC" && -n "${_CONDOR_JOB_AD:-}" ]]; then
    NPROC=$(awk '$1 == "RequestCpus" {print $3}' "$_CONDOR_JOB_AD")
fi
if [[ -n "$NPROC" ]]; then export RAYON_NUM_THREADS="$NPROC"; fi
{%- endif %}"""

# xes (the von Hamos XES tool) on a run's Jungfrau file, or with --combine on
# the detector sums a dataset's xes jobs saved (run_<label>_sum.h5), which it
# adds before extracting spectra. The calibration is copied in, so the job
# records what it used. xes writes into spectra/: run_<label>_<El><Ka|Kb>.csv
# (merged), run_<label>_<roi>.csv (per crystal) and PNGs, and for a single
# run run_<label>_sum.h5; pal reads the CSVs (jobs.xes_stats). It uses every
# core it sees (rayon), so it is held to the batch allocation.
XES_PROCESS = (
    XES_THREADS
    + r"""
cp "{{ calibration }}" xes.toml
"{{ xes }}" --version > xes_version.txt
"{{ xes }}" process{% if combine %} --combine{% endif %} \
{%- for f in files %}
    "{{ f }}" \
{%- endfor %}
{%- for arg in params.get("extra_args", []) %}
    {{ arg }} \
{%- endfor %}
    -c xes.toml -o spectra
"""
)

# Run the standard detector-space reduction independently for each calibration.
XES_MIXED_REDUCE = (
    XES_PROCESS[: XES_PROCESS.index('cp "{{ calibration }}"')]
    + r"""
"{{ xes }}" --version > xes_version.txt
{%- for group in calibration_groups %}
mkdir -p calibration-{{ loop.index }}/spectra
cp {{ group.calibration | shell_quote }} calibration-{{ loop.index }}/xes.toml
"{{ xes }}" process --combine \
{%- for f in group.files %}
    {{ f | shell_quote }} \
{%- endfor %}
{%- for arg in params.get("extra_args", []) %}
    {{ arg }} \
{%- endfor %}
    -c calibration-{{ loop.index }}/xes.toml -o calibration-{{ loop.index }}/spectra
{%- endfor %}
{{ pal_python | shell_quote }} xes_merge.py
"""
)

# xes_calibrate: a calibration (xes.toml) from a reference foil run's
# Jungfrau file. With `find_rois`, `xes find-rois` finds the analyser
# crystals afresh; without, the crystals of the previous calibration are used
# as they are. Either way `xes calibrate` then fits each crystal's reference
# lines into xes.toml, with diagnostics in out/ (rois_<label>.png from
# find-rois; calibration_<label>.png and calibration_<label>_spectra.png). If
# there is a previous calibration, its crystals are also drawn on this run's
# sum (out/previous/sum_<label>.png), to show whether they have drifted.
# `find_rois_args` and `calibrate_args`: more options for each.
XES_CALIBRATE = r"""
{%- if params.get("nproc") %}
export RAYON_NUM_THREADS={{ params.nproc }}
{%- elif nproc %}
export RAYON_NUM_THREADS={{ nproc }}
{%- else %}
NPROC="${OMP_NUM_THREADS:-}"
if [[ -z "$NPROC" && -n "${_CONDOR_JOB_AD:-}" ]]; then
    NPROC=$(awk '$1 == "RequestCpus" {print $3}' "$_CONDOR_JOB_AD")
fi
if [[ -n "$NPROC" ]]; then export RAYON_NUM_THREADS="$NPROC"; fi
{%- endif %}
"{{ xes }}" --version > xes_version.txt
mkdir -p out
{%- if previous %}
cp "{{ previous }}" previous.toml
{%- endif %}
{%- if find_rois %}
"{{ xes }}" find-rois "{{ file }}" \
{%- for arg in params.get("find_rois_args", []) %}
    {{ arg }} \
{%- endfor %}
    --element {{ element }} -o xes.toml --out out
{%- else %}
cp previous.toml xes.toml
{%- endif %}
{%- if previous %}
"{{ xes }}" sum "{{ file }}" -c previous.toml -o out/previous
{%- endif %}
"{{ xes }}" calibrate "{{ file }}" \
{%- for arg in params.get("calibrate_args", []) %}
    {{ arg }} \
{%- endfor %}
    -c xes.toml --out out
"""

BUILTIN_APPROACHES: dict[str, dict[str, dict]] = {
    "characterise": {
        # Images with fewer than `min_spots` strong spots are neither indexed
        # nor counted as hits. Most of a run's images don't index, and a failure
        # is slowest of all when every method is tried in turn, so only
        # `methods` (dials.ssx_index's `method`; empty for its default) are.
        "default-v1": {
            "note": "Index a sample of each run's frames with dials.ssx_index.",
            "script": CHARACTERISE_DEFAULT,
            "params": {"min_spots": 30, "methods": ["fft1d"]},
        },
        # A frame is a hit if it passes `select` (quicken's own rule: at
        # least 30 spots). `extra_args`: more quicken screen parameters.
        "quicken-v1": {
            "note": "Screen every frame of each run with quicken.",
            "script": CHARACTERISE_QUICKEN,
            "params": {"select": "n_spots >= 30"},
        },
    },
    "integrate": {
        "default-v1": {
            "note": "xia2.ssx with the run's geometry as it is (reference_geometry).",
            "script": INTEGRATE_DEFAULT,
        },
        # default-v1 with detector corrections (see INTEGRATE_DEFAULT).
        # PAL Rayonix MX225-HS, 4x4 binned: the data are dark-subtracted with
        # a +10 pedestal. 1.29 ADU/photon at 9.5 keV from the facility's
        # 0.136 ADU/keV, but the distortion correction's resampling smooths the
        # noise, so the measured variance/mean is about 0.6. Counts of 0 are
        # padding from the distortion correction; 65535 is saturated.
        "pedestal-v1": {
            "note": "default-v1 with Rayonix detector corrections: pedestal 10, "
            "gain 0.6, counts of 0 and 65535 masked.",
            "script": INTEGRATE_DEFAULT,
            "params": {"pedestal": 10, "gain": 0.6, "trusted_range": [1, 65534]},
        },
        # default-v1 and pedestal-v1, refining the geometry for each run
        # (INTEGRATE_REFINE)
        "refine-v1": {
            "note": "default-v1, but the geometry is only a starting point: "
            "xia2.ssx refines the detector for each run (starting_geometry).",
            "script": INTEGRATE_REFINE,
        },
        "pedestal-refine-v1": {
            "note": "pedestal-v1 with the detector refined for each run, as refine-v1.",
            "script": INTEGRATE_REFINE,
            "params": {"pedestal": 10, "gain": 0.6, "trusted_range": [1, 65534]},
        },
        "experimental-v1": {
            "note": "default-v1 under `module load dials/experimental` (the "
            "quicken backend); its xia2.ssx options go in extra_args.",
            "script": INTEGRATE_MODULE,
            "params": {"module": "dials/experimental", "extra_args": []},
        },
        "experimental-refine-v1": {
            "note": "experimental-v1, but the geometry is only a starting point: "
            "xia2.ssx refines the detector for each run (starting_geometry).",
            "script": INTEGRATE_MODULE_REFINE,
            "params": {"module": "dials/experimental", "extra_args": []},
        },
    },
    "reduce": {
        "default-v1": {
            "note": "xia2.ssx_reduce of all the runs.",
            "script": REDUCE_DEFAULT,
        },
        "experimental-v1": {
            "note": "default-v1 under `module load dials/experimental`.",
            "script": REDUCE_MODULE,
            "params": {"module": "dials/experimental"},
        },
        "split-odd-even-v1": {
            "note": "default-v1, plus separate reduces of the odd and even images.",
            "script": REDUCE_DEFAULT,
            "series_repeat": 2,
            "group_labels": ["odd", "even"],
        },
    },
    "downstream": {
        "dimple-v1": {
            "note": "dimple against the sample's PDB.",
            "script": DIMPLE_DEFAULT,
            "requires_pdb": True,
        },
    },
    # `extra_args`: more `xes process` options, e.g. --y-offset 0
    "xes": {"default-v1": {"script": XES_PROCESS}},
    "xes_reduce": {"default-v1": {"script": XES_PROCESS}},
    "xes_calibrate": {"default-v1": {"script": XES_CALIBRATE}},
}

BUILTIN_CURRENT = {
    "characterise": "quicken-v1",
    "integrate": "default-v1",
    "reduce": "default-v1",
    "downstream": "dimple-v1",
    "xes": "default-v1",
    "xes_reduce": "default-v1",
    "xes_calibrate": "default-v1",
}

"""Built-in processing approaches.

An approach is a named recipe for one stage. Its script is a Jinja template
rendered into a bash job script. Changing any part of an approach changes its
fingerprint, which makes every result produced by it stale.
"""

from __future__ import annotations

INTEGRATE_DEFAULT = r"""
{%- if make_nxs %}
if [[ ! -f "{{ nxs_file }}" ]]; then
    echo "Generating {{ nxs_file }}"
    "{{ pal_python }}" -m pal.rayonix2nxs "{{ raw_file }}" -o "{{ nxs_file }}"
fi
{%- endif %}
xia2.ssx \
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

DIMPLE_DEFAULT = r"""
dimple "{{ mtz }}" "{{ sample.pdb }}" out {{ params.get("extra_args", []) | join(" ") }}
"""

BUILTIN_APPROACHES: dict[str, dict[str, dict]] = {
    "integrate": {
        "default-v1": {"script": INTEGRATE_DEFAULT},
    },
    "reduce": {
        "default-v1": {"script": REDUCE_DEFAULT},
        "split-odd-even-v1": {
            "script": REDUCE_DEFAULT,
            "series_repeat": 2,
            "group_labels": ["odd", "even"],
        },
    },
    "downstream": {
        "dimple-v1": {"script": DIMPLE_DEFAULT, "requires_pdb": True},
    },
}

BUILTIN_CURRENT = {
    "integrate": "default-v1",
    "reduce": "default-v1",
    "downstream": "dimple-v1",
}

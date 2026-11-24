"""Write a NeXus (NXmx) wrapper for a PAL Rayonix h5 file.

Ported from the 2024 xfel-pal tool. Not yet checked against this beamtime's files.
"""

from __future__ import annotations

import copy
import datetime
import sys
from argparse import ArgumentParser
from pathlib import Path
from typing import Any, ClassVar, Generic, Literal, TypeVar

import dateutil.tz
import h5py
import numpy as np
import pint
from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

BOLD = "\033[1m"
NC = "\033[0m"


class AttrValue(BaseModel, Generic[T]):
    value: T

    model_config = ConfigDict(arbitrary_types_allowed=True)


class AttrStringShortName(AttrValue[str]):
    short_name: str | None = None


class AttrTransformation(AttrValue[pint.Quantity]):
    transformation_type: Literal["translation", "rotation"] | None = None
    vector: tuple[float, float, float]
    offset: tuple[float, float, float] | None = None
    depends_on: str = "."


def _handle_grouped_default(
    group: str,
    kwargs: dict[str, Any],
    *,
    solo_name: str,
    rename: str | None = None,
) -> None:
    """For a class that has groups, allow a singular init property"""
    if (item := kwargs.pop(solo_name, None)) is not None:
        rename = rename or solo_name
        if group in kwargs:
            raise ValueError(
                f"Cannot specify singular {solo_name} and {group} dictionary"
            )
        kwargs.setdefault(group, {})[rename] = item


def _read_all_nexus_attrs(
    name: str, target: type[BaseModel] | BaseModel
) -> set[str] | dict[str, Any] | None:
    if not isinstance(target, type):
        target = type(target)

    attrs = None

    # Each class declares its own as a ClassVar; gather them up the hierarchy.
    for parent in target.__mro__:
        value = vars(parent).get(name)
        if value is None:
            continue
        if attrs is None:
            copied_attrs = copy.copy(value)
            if not isinstance(copied_attrs, (set, dict)):
                copied_attrs = set(copied_attrs)
            attrs = copied_attrs
        else:
            attrs.update(value)
    return attrs or None


def _external_link_via_vds(
    target_obj: h5py.Dataset, target_file_path: Path | None = None
) -> h5py.VirtualLayout:
    """
    Create an ExternalLink equivalent (1:1) but as a VDS layout.

    This is required to put attributes on ExternalLinks. Technique copied
    from Aaron's jf4m_geom2nexus.py.
    """
    layout = h5py.VirtualLayout(shape=target_obj.shape, dtype=target_obj.dtype)
    source = h5py.VirtualSource(
        str(target_file_path), target_obj.name, target_obj.shape
    )
    layout[:] = source
    return layout


def _apply_single_to_node(
    target: h5py.Group,
    name: str,
    value: Any,
    *,
    is_attr: bool = False,
    path: list[str] = [],
):
    if isinstance(value, datetime.datetime):
        timestamp = (
            value.replace(microsecond=0)
            .astimezone(dateutil.tz.UTC)
            .replace(tzinfo=None)
            .isoformat()
            + "Z"
        )
        if is_attr:
            target.attrs[name] = timestamp
        else:
            target[name] = timestamp
    elif isinstance(value, NXobject):
        node = target.create_group(name)
        value.apply_to_node(node, path=[*path, name])
    elif isinstance(value, h5py.VirtualLayout):
        target.create_virtual_dataset(name, value)
    elif isinstance(value, (h5py.Dataset, h5py.ExternalLink)):
        target[name] = value
    elif isinstance(value, (int, float)):
        target[name] = value
    elif isinstance(value, AttrValue):
        if is_attr:
            raise ValueError(
                f"Cannot have an AttrValue ({name}) classed as an attribute"
            )
        # target[name] = value.value
        _apply_single_to_node(target, name, value.value, path=path)
        attrs = value.model_dump()
        attrs.pop("value")
        for attrname, attrval in attrs.items():
            if attrval is None:
                continue
            if isinstance(attrval, tuple):
                attrval = np.array(attrval)
            target[name].attrs[attrname] = attrval
    elif isinstance(value, str):
        if is_attr:
            target.attrs[name] = value
        else:
            target[name] = value
    elif isinstance(value, pint.Quantity):
        _apply_single_to_node(target, name, value.magnitude, path=path)
        target[name].attrs["units"] = str(value.units)
    elif isinstance(value, np.generic):
        if is_attr:
            target.attrs[name] = value
        else:
            target[name] = value
    elif isinstance(value, tuple):
        nval = np.array(value)
        if is_attr:
            target.attrs[name] = nval
        else:
            target[name] = nval
    elif isinstance(value, np.ndarray):
        target[name] = value
    elif value is None:
        pass
    else:
        raise RuntimeError(
            f"Do not know how to handle field type: {type(value)} on path {'/'.join(path + [name])}"
        )


class NXobject(BaseModel):
    def apply_to_node(self, target: h5py.Group, path: list[str] | None = None):
        path = path or target.name.split("/")[1:]
        target.attrs["NX_class"] = type(self).__name__
        attrs = _read_all_nexus_attrs("nexus_attrs", self) or set()
        base_fields = set(type(self).model_fields.keys())
        # Grouped attrs can have any name but are are dicts for typing
        grouped_attrs = _read_all_nexus_attrs("nexus_groups", self) or set()
        assert isinstance(grouped_attrs, set)
        base_fields -= grouped_attrs
        # Make a map of all the grouped subobjects
        # TODO: Validate for name collisions
        subobjs = {k: v for d in grouped_attrs for k, v in getattr(self, d).items()}

        # Base fields
        for name in base_fields:
            _apply_single_to_node(
                target, name, getattr(self, name), is_attr=name in attrs, path=path
            )

        # Handle grouped attributes
        for k, v in subobjs.items():
            _apply_single_to_node(target, k, v, path=path)

    extra_fields: dict[str, Any] = {}

    model_config = ConfigDict(arbitrary_types_allowed=True)

    nexus_groups: ClassVar[list[str]] = ["extra_fields"]


class NXsource(NXobject):
    name: AttrStringShortName | None = None
    type: str | None = None
    frequency: pint.Quantity | None = None


class NXbeam(NXobject):
    incident_wavelength: pint.Quantity | None


class NXdetector_module(NXobject):
    data_origin: tuple[float, float] | tuple[float, float, float]
    data_size: tuple[float, float] | tuple[float, float, float]
    fast_pixel_direction: AttrTransformation
    slow_pixel_direction: AttrTransformation
    module_offset: AttrTransformation | None = None


class NXdetector(NXobject):
    description: str | None = None
    local_name: str | None = None
    depends_on: str | None = None
    sensor_material: str | None = None
    sensor_thickness: pint.Quantity | None = None
    bit_depth_readout: int | None = None
    beam_center_x: pint.Quantity | None = None
    beam_center_y: pint.Quantity | None = None
    x_pixel_size: pint.Quantity | None = None
    y_pixel_size: pint.Quantity | None = None
    distance: pint.Quantity | None = None

    detector_module: dict[str, NXdetector_module] = {}

    type: str | None = None

    def __init__(self, **kwargs):
        _handle_grouped_default("detector_module", solo_name="module", kwargs=kwargs)
        super().__init__(**kwargs)

    nexus_groups: ClassVar[list[str]] = ["detector_module"]


class NXinstrument(NXobject):
    def __init__(self, **kwargs):
        _handle_grouped_default("detectors", kwargs, solo_name="detector")
        super().__init__(**kwargs)

    name: AttrStringShortName | None = None
    beam: NXbeam | None = None

    detectors: dict[str, NXdetector] = {}

    nexus_groups: ClassVar[list[str]] = ["detectors"]


class NXdata(NXobject):
    def __init__(self, **kwargs):
        _handle_grouped_default(
            "datas", solo_name="data", kwargs=kwargs, rename="data_000001"
        )
        super().__init__(**kwargs)

    datas: dict[str, h5py.Dataset | h5py.ExternalLink] = {}

    nexus_groups: ClassVar[list[str]] = ["datas"]


class NXtransformations(NXobject):
    axes: dict[str, AttrTransformation] = {}

    nexus_groups: ClassVar[list[str]] = ["axes"]


class NXsample(NXobject):
    name: str | None
    depends_on: str | None = "."
    transformations: dict[str, NXtransformations] = {}

    nexus_groups: ClassVar[list[str]] = ["transformations"]


class NXentry(NXobject):
    definition: Literal["NXmx"] = "NXmx"
    start_time: datetime.datetime | None
    end_time: datetime.datetime | None = None
    end_time_estimated: datetime.datetime | None
    data: NXdata | None = None
    sample: NXsample | None = None
    source: NXsource | None = None
    instrument: NXinstrument | None = None


class NXroot(NXobject):
    file_name: str | None
    file_time: datetime.datetime | None = Field(
        # Naive UTC, as the 2024 tool wrote it
        default_factory=lambda: datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    )
    HDF5_Version: str = h5py.version.hdf5_version
    entry: NXentry | None = None

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    nexus_attrs: ClassVar[list[str]] = [
        "file_name",
        "file_time",
        "HDF5_Version",
    ]


class PALH5:
    def __init__(self, filename: Path) -> None:
        self.filename = filename
        self.handle = h5py.File(self.filename)

        # Work out what the run number is
        runs = [
            int(x[1:])
            for x in self.handle.keys()
            if x.startswith("R") and x[1:].isdigit()
        ]
        assert len(runs) == 1, "More than one run in file, dont know how to handle"

        self.runs = {r: PALRayonixRun(self, self.handle[f"R{r:04d}"]) for r in runs}
        self.run = self.runs[runs[0]]

        # Cross-check the self-recorded header
        for n, data in self.runs.items():
            assert data.run_number == n

    def __getitem__(self, path):
        return self.handle[path]


class PALRayonixRun:
    def __init__(self, parent: PALH5, group: h5py.Group):
        self.parent = parent
        self.group = group
        assert "raymx_data" in self.group["scan_dat"]

    def __getitem__(self, item):
        return self.group[item]

    @property
    def run_number(self) -> int:
        return self.group["header/RunNumber"][()]

    @property
    def data_path(self) -> str:
        return self.group["scan_dat/raymx_data"].name

    @property
    def time(self) -> datetime.datetime:
        SK = dateutil.tz.gettz("Asia/Seoul")
        return datetime.datetime.strptime(
            self.group["header/time"].asstr()[()], "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=SK)

    @property
    def wavelength(self) -> h5py.Dataset:
        return self.group["scan_dat/photon_wavelength"]

    @property
    def detector_model(self) -> str:
        return self.group["header/detector_0_modelname"].asstr()[()]

    @property
    def detector_name(self) -> str:
        return self.group["header/detector_0_name"].asstr()[()]

    @property
    def detector_distance(self) -> str:
        return self.group["header/detector_0_distance"][()]


def main(argv: list[str] | None = None) -> None:
    parser = ArgumentParser(description="Convert PAL Rayonix H5 file to nexus")
    parser.add_argument(
        "-o",
        "--output",
        help="destination file (or directory) to write. Default: Same name as input, with .nxs",
        default=None,
        type=Path,
    )
    parser.add_argument("input", help="Input h5 file to reference", type=Path)
    parser.add_argument(
        "-d", "--distance", help="Known distance to Detector, in mm", type=float
    )
    parser.add_argument(
        "-w", "--wavelength", help="Known wavelength (Angstrom)", type=float
    )
    args = parser.parse_args(argv)

    if not args.output:
        args.output = Path(args.input.with_suffix(".nxs").name)
    elif args.output.is_dir():
        args.output = args.output / args.input.with_suffix(".nxs")

    print(f"Reading {BOLD}{args.input}{NC}")

    source = PALH5(args.input)
    if args.input.resolve().parent == args.output.resolve().parent:
        if args.input.name == args.output.name:
            sys.exit("Error: Output filename is same as input filename")
        print("Output to same folder as input; doing relative links")
        source.filename = Path(args.input.name)

    # NXmx requires an estimated end time
    rate = source.run["header/xray_repetition_rate"][()]
    num_images = source[source.run.data_path].shape[0]
    end_time_estimated = source.run.time + datetime.timedelta(seconds=num_images / rate)
    pal_frequency = pint.Quantity(rate, "Hz")

    # Generate the tz_offset NXmx wants. The spec asks for: "ISO 8601
    # time_zone offset from UTC". Interpreting as e.g. +08:00.
    utc_offset = source.run.time.utcoffset()
    if utc_offset is None:
        raise ValueError("Run start time has no time zone")
    tz_offset = utc_offset.total_seconds()
    tz_offset_str = f"{tz_offset // 3600:+03.0f}:{tz_offset % 3600:02.0f}"

    # Work out the dimension values
    # Known hardcoded Rayonix MX225HS size values
    detector_size = pint.Quantity(225 / 1000.0, "m")
    # max_pixels = 5760
    size_s, size_f = source.run["header/detector_0_number_of_pixel"]
    detector_distance = pint.Quantity(
        args.distance or source.run.detector_distance, "mm"
    )
    x_pixel_size = detector_size / size_f
    y_pixel_size = detector_size / size_s

    detector = NXdetector(
        description="Rayonix " + source.run.detector_model.upper(),
        local_name=source.run.detector_name,
        depends_on="/entry/instrument/transformations/det_z",
        type="CCD",
        x_pixel_size=x_pixel_size,
        y_pixel_size=y_pixel_size,
        beam_center_x=pint.Quantity(size_s / 2, "pixels"),
        beam_center_y=pint.Quantity(size_f / 2, "pixels"),
        sensor_material="Si",
        sensor_thickness=pint.Quantity(320, "microns"),
        distance=detector_distance,
        detector_module={
            "module": NXdetector_module(
                data_origin=(0, 0),
                data_size=(size_s, size_f),
                fast_pixel_direction=AttrTransformation(
                    value=x_pixel_size,
                    transformation_type="translation",
                    offset=(0, 0, 0),
                    vector=(-1, 0, 0),
                    depends_on="/entry/instrument/detector/module/module_offset",
                ),
                slow_pixel_direction=AttrTransformation(
                    value=y_pixel_size,
                    transformation_type="translation",
                    offset=(0, 0, 0),
                    vector=(0, -1, 0),
                    depends_on="/entry/instrument/detector/module/module_offset",
                ),
                module_offset=AttrTransformation(
                    value=pint.Quantity(0, "m"),
                    transformation_type="translation",
                    offset=(
                        (detector_size / 2).magnitude,
                        (detector_size / 2).magnitude,
                        0,
                    ),
                    vector=(1, 0, 0),
                    depends_on="/entry/instrument/transformations/det_z",
                ),
            )
        },
    )

    sample = NXsample(
        name="sample",
        depends_on="/entry/sample/transformations/omega",
        transformations={
            "transformations": NXtransformations(
                axes={
                    "omega": AttrTransformation(
                        value=pint.Quantity(np.zeros((num_images,)), "deg"),
                        transformation_type="rotation",
                        vector=(0, 1, 0),
                        depends_on=".",
                    )
                }
            )
        },
    )
    root = NXroot(
        file_name=args.output.name,
        entry=NXentry(
            start_time=source.run.time,
            end_time_estimated=end_time_estimated,
            source=NXsource(
                name=AttrStringShortName(value="PAL-XFEL", short_name="PAL-XFEL"),
                type="Free-Electron Laser",
                frequency=pal_frequency,
            ),
            data=NXdata(data=h5py.ExternalLink(source.filename, source.run.data_path)),
            sample=sample,
            instrument=NXinstrument(
                name=AttrStringShortName(value="PAL-SFX", short_name="PAL-SFX"),
                detector=detector,
                extra_fields={
                    "time_zone": tz_offset_str,
                    "transformations": NXtransformations(
                        axes={
                            "det_z": AttrTransformation(
                                value=detector_distance,
                                transformation_type="translation",
                                vector=(0, 0, 1),
                            )
                        }
                    ),
                },
            ),
        ),
    )

    assert root.entry is not None and root.entry.instrument is not None
    root.entry.instrument.beam = NXbeam(
        incident_wavelength=pint.Quantity(
            np.array(source.run.wavelength),
            units="angstrom",
        )
    )

    print(f"Writing to {BOLD}{args.output}{NC}")
    with h5py.File(args.output, "w") as nxs:
        root.apply_to_node(nxs)

    # TODO:
    # Verify detector sensor material and thickness
    # Beam incident_polarization_stokes


if __name__ == "__main__":
    main()

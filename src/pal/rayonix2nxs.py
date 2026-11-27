"""Write a NeXus (NXmx) wrapper for a PAL Rayonix h5 file.

Ported from the 2024 xfel-pal tool. Checked against a November 2026 file
for layout and pixel reading. Pixel size and beam centre come from the file;
the header distance isn't trusted, so --distance can set the measured one. pal
doesn't pass it: its jobs apply nexus.distance at import, or a refined
reference_geometry, which overrides all of these.
"""

from __future__ import annotations

import copy
import datetime
import math
import os
import struct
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

# pint's application registry loads its unit definitions lazily, on first use,
# and not thread-safely: a second thread using it meanwhile sees a half-loaded
# registry ("'Hz' is not defined in the unit registry"). The server converts
# in more than one thread, so load it now, under the import lock.
pint.Quantity(1, "Hz")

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
    saturation_value: int | None = None
    underload_value: int | None = None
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
    def __init__(self, parent: PALH5 | None, group: h5py.Group):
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
    def detector_distance(self) -> float:
        return float(self.group["header/detector_0_distance"][()])

    def marccd_pixel_size(self) -> tuple[float, float] | None:
        """(fast, slow) pixel size in mm from the per-frame MarCCD header.

        Each frame carries the 4096-byte TIFF+MarCCD header the detector wrote;
        pixelsize_x/y are int32 nanometres at 1024+772/776.
        """
        if "scan_dat/raymx_header" not in self.group:
            return None
        header = self.group["scan_dat/raymx_header"][0].tobytes()
        if len(header) < 1024 + 780 or header[:4] != b"II*\x00":
            return None
        x_nm, y_nm = struct.unpack_from("<ii", header, 1024 + 772)
        if x_nm <= 0 or y_nm <= 0:
            return None
        return x_nm / 1e6, y_nm / 1e6

    def pyfai_geometry(self, shape: tuple[int, int]) -> PyFAIGeometry | None:
        """The beamline's pyFAI calibration (header/ai_setting), if present and
        for this image size. Lengths there are in mm, angles in radians."""
        if "header/ai_setting" not in self.group:
            return None
        ai = self.group["header/ai_setting"]
        try:
            if (int(ai["dim1"][()]), int(ai["dim2"][()])) != shape:
                return None
            dist, poni1, poni2, rot1, rot2 = (
                float(ai[k][()]) for k in ("distance", "poni1", "poni2", "rot1", "rot2")
            )
        except KeyError:
            return None
        # pyFAI's conversion to the direct-beam (Fit2D) geometry. Its distance
        # is not used: the distance is measured separately (--distance).
        return PyFAIGeometry(
            beam_fast=poni2 - dist * math.tan(rot1),
            beam_slow=poni1 + dist * math.tan(rot2) / math.cos(rot1),
        )

    def pixel_size(self, shape: tuple[int, int]) -> tuple[tuple[float, float], str]:
        """(fast, slow) pixel size in mm for an image of (slow, fast) `shape`,
        and where it came from."""
        if pixel_mm := self.marccd_pixel_size():
            return pixel_mm, "MarCCD frame header"
        # The MX225HS's nominal 225 mm, for files without the frame header
        return (225 / shape[1], 225 / shape[0]), "nominal 225 mm"

    def stored_beam_centre(
        self, shape: tuple[int, int]
    ) -> tuple[tuple[float, float], str]:
        """(fast, slow) beam centre in pixels from the file: its pyFAI
        calibration, else the image centre. And where it came from."""
        pixel_mm, _ = self.pixel_size(shape)
        if pyfai := self.pyfai_geometry(shape):
            return (
                pyfai.beam_fast / pixel_mm[0],
                pyfai.beam_slow / pixel_mm[1],
            ), "pyFAI calibration"
        return (shape[1] / 2, shape[0] / 2), "image centre"


class PyFAIGeometry(BaseModel):
    """Where the beam hits the detector, in mm from the first pixel's corner."""

    beam_fast: float
    beam_slow: float


def _frame_list(text: str) -> list[int]:
    """Frame numbers from text like 5, 10-20 or 1,5,10-12."""
    frames: list[int] = []
    for part in text.split(","):
        first, _, last = part.strip().partition("-")
        lo = int(first)
        hi = int(last) if last else lo
        if hi < lo:
            raise ValueError(f"{part}: range goes backwards")
        frames.extend(range(lo, hi + 1))
    return frames


def _copy_frames(
    data: h5py.Dataset, frames: list[int], group: h5py.Group, source: Path
) -> None:
    """Copy `frames` (from 0) of `data` into `group`, one frame at a time."""
    out = group.create_dataset(
        "data_000001",
        shape=(len(frames), *data.shape[1:]),
        dtype=data.dtype,
        chunks=(1, *data.shape[1:]),
        compression="gzip",
        compression_opts=1,
    )
    for i, frame in enumerate(frames):
        out[i] = data[frame]
    # Where they came from, as attributes, which NXmx readers ignore
    out.attrs["source_file"] = str(source)
    out.attrs["source_frames"] = np.array(frames) + 1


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
        "-d",
        "--distance",
        help="Measured distance to Detector, in mm. Default: "
        "header/detector_0_distance (the pyFAI calibration's is not used)",
        type=float,
    )
    pixel_pair = lambda s: tuple(float(x) for x in s.split(","))  # noqa: E731
    beam = parser.add_mutually_exclusive_group()
    beam.add_argument(
        "-b",
        "--beam-centre",
        help="Beam centre as FAST,SLOW in pixels. Default: the file's pyFAI "
        "calibration, else the image centre",
        type=pixel_pair,
    )
    beam.add_argument(
        "--beam-shift",
        metavar="FAST,SLOW",
        help="Move the beam centre by FAST,SLOW pixels from --shift-from. "
        "Write negative values as --beam-shift=-2,3",
        type=pixel_pair,
    )
    parser.add_argument(
        "--shift-from",
        choices=["stored", "panel"],
        default="stored",
        help="What --beam-shift is relative to: the stored beam centre (the "
        "file's pyFAI calibration, else the image centre; default) or the "
        "image centre",
    )
    parser.add_argument(
        "-w", "--wavelength", help="Known wavelength (Angstrom)", type=float
    )
    parser.add_argument(
        "--frames",
        metavar="SPEC",
        type=_frame_list,
        help="Only these frames (from 1), e.g. 5, 10-20 or 1,5,10-12; "
        "implies --standalone",
    )
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="Copy the image data into the file instead of linking to the h5",
    )
    args = parser.parse_args(argv)

    if not args.output:
        args.output = Path(args.input.with_suffix(".nxs").name)
    elif args.output.is_dir():
        args.output = args.output / args.input.with_suffix(".nxs").name

    print(f"Reading {BOLD}{args.input}{NC}")

    source = PALH5(args.input)
    data = source[source.run.data_path]
    total = data.shape[0]
    # Frames (from 0) copied into the file; None links to the h5's data
    frames: list[int] | None = None
    if args.frames is not None:
        outside = [f for f in args.frames if not 1 <= f <= total]
        if outside:
            sys.exit(f"Error: frame {outside[0]} is outside 1-{total}")
        frames = [f - 1 for f in args.frames]
    elif args.standalone:
        frames = list(range(total))
    num_images = total if frames is None else len(frames)

    if args.input.resolve().parent == args.output.resolve().parent:
        if args.input.name == args.output.name:
            sys.exit("Error: Output filename is same as input filename")
        if frames is None:
            print("Output to same folder as input; doing relative links")
            source.filename = Path(args.input.name)
    if frames is not None:
        print(f"  copying {num_images} of {total} frames into the file")

    # NXmx requires an estimated end time
    rate = source.run["header/xray_repetition_rate"][()]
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
    size_s, size_f = (int(n) for n in source.run["header/detector_0_number_of_pixel"])
    data_shape = tuple(source[source.run.data_path].shape[1:])
    if data_shape != (size_s, size_f):
        sys.exit(f"Error: header says {size_s}x{size_f} pixels, data is {data_shape}")
    pixel_mm, pixel_source = source.run.pixel_size((size_s, size_f))
    x_pixel_size = pint.Quantity(pixel_mm[0] / 1000, "m")
    y_pixel_size = pint.Quantity(pixel_mm[1] / 1000, "m")

    header_distance = source.run.detector_distance
    if args.distance:
        distance_mm, distance_source = args.distance, "--distance"
    else:
        distance_mm, distance_source = header_distance, "header detector_0_distance"
    panel_centre = (size_f / 2, size_s / 2)
    stored_px, stored_source = source.run.stored_beam_centre((size_s, size_f))
    if args.beam_centre:
        beam_px, beam_source = args.beam_centre, "--beam-centre"
    elif args.beam_shift:
        if args.shift_from == "panel":
            base_px, base_source = panel_centre, "image centre"
        else:
            base_px, base_source = stored_px, stored_source
        dx, dy = args.beam_shift
        beam_px = (base_px[0] + dx, base_px[1] + dy)
        beam_source = (
            f"{base_source} {base_px[0]:.1f}, {base_px[1]:.1f} {dx:+g}, {dy:+g}"
        )
    else:
        beam_px, beam_source = stored_px, stored_source
    print(
        f"  pixel size  {pixel_mm[0] * 1000:.2f} x {pixel_mm[1] * 1000:.2f} µm ({pixel_source})"
    )
    print(f"  distance    {distance_mm:.2f} mm ({distance_source})")
    print(f"  beam centre {beam_px[0]:.1f}, {beam_px[1]:.1f} px ({beam_source})")
    if args.distance and abs(distance_mm - header_distance) > 1:
        print(f"  note: header detector_0_distance is {header_distance:.2f} mm")
    detector_distance = pint.Quantity(distance_mm, "mm")

    detector = NXdetector(
        description="Rayonix " + source.run.detector_model.upper(),
        local_name=source.run.detector_name,
        depends_on="/entry/instrument/transformations/det_z",
        type="CCD",
        x_pixel_size=x_pixel_size,
        y_pixel_size=y_pixel_size,
        beam_center_x=pint.Quantity(beam_px[0], "pixels"),
        beam_center_y=pint.Quantity(beam_px[1], "pixels"),
        sensor_material="Si",
        sensor_thickness=pint.Quantity(320, "microns"),
        # dxtbx takes this as the highest trusted count; 65535 is saturated
        saturation_value=65534,
        # and this as the lowest. The data are dark-subtracted with a +10
        # pedestal, so read noise never reaches 0; the zeros are the padding
        # left round the edge by the distortion correction.
        underload_value=1,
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
                    # Puts the beam (the origin) at the beam centre pixel
                    offset=(
                        (beam_px[0] * x_pixel_size).magnitude,
                        (beam_px[1] * y_pixel_size).magnitude,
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
            data=NXdata(data=h5py.ExternalLink(source.filename, source.run.data_path))
            if frames is None
            else NXdata(),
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
    wavelength = np.array(source.run.wavelength)
    if frames is not None and wavelength.ndim == 1 and len(wavelength) == total:
        wavelength = wavelength[frames]
    root.entry.instrument.beam = NXbeam(
        incident_wavelength=pint.Quantity(wavelength, units="angstrom")
    )

    print(f"Writing to {BOLD}{args.output}{NC}")
    # Written under a temporary name in the same directory (so relative links
    # still hold) and renamed into place: a job checks only that the .nxs
    # exists, so a conversion that dies part way must not leave one behind.
    # The pid keeps two jobs converting the same run apart.
    partial = args.output.with_name(f".{args.output.name}.{os.getpid()}.partial")
    try:
        with h5py.File(partial, "w") as nxs:
            root.apply_to_node(nxs)
            if frames is not None:
                _copy_frames(data, frames, nxs["entry/data"], args.input.resolve())
        partial.replace(args.output)
    finally:
        partial.unlink(missing_ok=True)

    # TODO:
    # Verify detector sensor material and thickness
    # Beam incident_polarization_stokes


if __name__ == "__main__":
    main()

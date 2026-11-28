import Box from "@mui/material/Box";
import FormControlLabel from "@mui/material/FormControlLabel";
import Switch from "@mui/material/Switch";
import Typography from "@mui/material/Typography";
import useMediaQuery from "@mui/material/useMediaQuery";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import { call, client, type Schemas } from "../api/client";
import { Loaded, Muted } from "./common";

type Line = Schemas["XesLineOut"];
type RunOffset = Schemas["XesRunOffset"];
type Spectrum = Schemas["SpectrumOut"];

const HC_EV_A = 12398.419843;
const GREEK: Record<string, string> = { Ka: "Kα", Kb: "Kβ" };

// Chart colours by role; canvas needs them resolved, so one set per scheme.
// Crystals take the categorical slots in a fixed order.
const COLORS = {
  light: {
    ink: "#191919",
    muted: "#666666",
    grid: "rgba(0,0,0,0.08)",
    band: "rgba(25,25,25,0.14)",
    reference: "#c4314b",
    series: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"],
  },
  dark: {
    ink: "#efefef",
    muted: "#9c9c9c",
    grid: "rgba(255,255,255,0.09)",
    band: "rgba(239,239,239,0.16)",
    reference: "#eb6263",
    series: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef"],
  },
};
type Colors = (typeof COLORS)["light"];

/** 1, 2 or 5 times a power of ten, near `raw`. */
function niceStep(raw: number): number {
  const p = 10 ** Math.floor(Math.log10(raw));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p;
}

/** A crystal's spectrum on the merged energy grid (linear interpolation),
 * scaled so its maximum matches the merged maximum, to compare shapes. */
function onGrid(grid: number[], s: Spectrum, top: number): (number | null)[] {
  const out: (number | null)[] = [];
  // Crystal spectra are per pixel and may run either way in energy
  const order = s.energy.map((_, i) => i).sort((a, b) => s.energy[a] - s.energy[b]);
  const e = order.map((i) => s.energy[i]);
  const v = order.map((i) => s.signal[i]);
  let j = 0;
  for (const x of grid) {
    if (x < e[0] || x > e[e.length - 1]) {
      out.push(null);
      continue;
    }
    while (j < e.length - 2 && e[j + 1] < x) j++;
    const t = e[j + 1] === e[j] ? 0 : (x - e[j]) / (e[j + 1] - e[j]);
    out.push(v[j] + t * (v[j + 1] - v[j]));
  }
  const max = Math.max(...out.map((y) => y ?? -Infinity));
  const k = max > 0 ? top / max : 1;
  return out.map((y) => (y == null ? null : y * k));
}

function fmtEnergy(e: number | null): string {
  return e == null ? "—" : `${e.toFixed(2)} eV · ${(HC_EV_A / e).toFixed(5)} Å`;
}

function fmtCount(v: number | null): string {
  return v == null ? "—" : Math.abs(v) >= 1e4 ? v.toExponential(3) : v.toFixed(1);
}

/** `compact`: a small plot of the merged line alone, for the Datasets
 * listing: no legend, cursor, wavelength axis or axis titles, and the
 * reference lines labelled by name only. */
function options(
  line: Line,
  width: number,
  c: Colors,
  crystals: boolean,
  height = 320,
  compact = false,
): uPlot.Options {
  const m = line.merged;
  const font = compact ? "10px system-ui, sans-serif" : "12px system-ui, sans-serif";
  const axis = {
    stroke: c.muted,
    font,
    labelFont: font,
    grid: { stroke: c.grid, width: 1 },
    ticks: { stroke: c.grid, width: 1 },
  };
  const wavelengthAxis: uPlot.Axis = {
    ...axis,
    scale: "x",
    side: 0,
    label: "Wavelength (Å)",
    grid: { show: false },
    // Ticks at round wavelengths, placed on the energy scale
    splits: (_u, _i, min, max) => {
      const lo = HC_EV_A / max;
      const hi = HC_EV_A / min;
      const step = niceStep((hi - lo) / 6);
      const out = [];
      for (let w = Math.ceil(lo / step) * step; w <= hi; w += step) out.push(HC_EV_A / w);
      return out;
    },
    values: (_u, splits) => {
      if (splits.length < 2) return splits.map((e) => (HC_EV_A / e).toFixed(4));
      const step = Math.abs(HC_EV_A / splits[0] - HC_EV_A / splits[1]);
      const digits = Math.max(0, Math.ceil(-Math.log10(step) + 0.01));
      return splits.map((e) => (HC_EV_A / e).toFixed(digits));
    },
  };
  return {
    width,
    height,
    cursor: compact
      ? { show: false, drag: { x: false, y: false } }
      : { drag: { x: true, y: false }, points: { size: 7 } },
    scales: { x: { time: false } },
    legend: compact ? { show: false } : { live: true },
    series: [
      { label: "Energy", value: (_u, v) => fmtEnergy(v) },
      {
        label: `${line.element} ${GREEK[line.emission]} merged`,
        stroke: c.ink,
        width: 2,
        value: (_u, v) => fmtCount(v),
      },
      ...(crystals
        ? line.crystals.map((s, i) => ({
            label: `${s.name} (scaled)`,
            stroke: c.series[i % c.series.length],
            width: 1,
            spanGaps: false,
            value: (_u: uPlot, v: number | null) => fmtCount(v),
          }))
        : []),
    ],
    axes: compact
      ? [
          { ...axis, size: 24, values: (_u, splits) => splits.map((v) => v.toFixed(0)) },
          { ...axis, size: 40, values: (_u, s) => s.map(fmtCount) },
        ]
      : [
          {
            ...axis,
            label: "Energy (eV)",
            values: (_u, splits) => splits.map((v) => v.toFixed(0)),
          },
          { ...axis, label: "Photons", size: 64, values: (_u, s) => s.map(fmtCount) },
          wavelengthAxis,
        ],
    hooks: {
      // Error band under the merged line, before the series are drawn
      drawAxes: [
        (u) => {
          const ctx = u.ctx;
          const n = m.energy.length;
          if (!n) return;
          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();
          ctx.beginPath();
          for (let i = 0; i < n; i++) {
            const x = u.valToPos(m.energy[i], "x", true);
            const y = u.valToPos(m.signal[i] + m.error[i], "y", true);
            if (i) ctx.lineTo(x, y);
            else ctx.moveTo(x, y);
          }
          for (let i = n - 1; i >= 0; i--) {
            ctx.lineTo(
              u.valToPos(m.energy[i], "x", true),
              u.valToPos(m.signal[i] - m.error[i], "y", true),
            );
          }
          ctx.closePath();
          ctx.fillStyle = c.band;
          ctx.fill();
          ctx.restore();
        },
      ],
      // Reference lines, labelled with energy and wavelength
      draw: [
        (u) => {
          const ctx = u.ctx;
          const { left, top, width: w, height: h } = u.bbox;
          const px = devicePixelRatio;
          const min = u.scales.x.min ?? 0;
          const max = u.scales.x.max ?? 0;
          const shown = line.reference
            .filter((r) => r.energy_ev >= min && r.energy_ev <= max)
            .sort((a, b) => a.energy_ev - b.energy_ev);
          ctx.save();
          ctx.font = `${(compact ? 10 : 11) * px}px system-ui, sans-serif`;
          const rowEnds: number[] = [];
          for (const r of shown) {
            const x = u.valToPos(r.energy_ev, "x", true);
            ctx.strokeStyle = c.reference;
            ctx.lineWidth = px;
            ctx.setLineDash([5 * px, 4 * px]);
            ctx.beginPath();
            ctx.moveTo(x, top);
            ctx.lineTo(x, top + h);
            ctx.stroke();
            ctx.setLineDash([]);
            // Two-line label; a lower row when it would overlap the last one
            const texts = compact
              ? [r.label]
              : [r.label, `${r.energy_ev.toFixed(2)} eV`, `${r.wavelength_a.toFixed(4)} Å`];
            const tw = Math.max(...texts.map((t) => ctx.measureText(t).width));
            const right = x + 4 * px + tw > left + w;
            const x0 = right ? x - 4 * px - tw : x + 4 * px;
            let row = rowEnds.findIndex((end) => end < Math.min(x0, x));
            if (row < 0) row = rowEnds.length;
            rowEnds[row] = Math.max(x0 + tw, x);
            const y0 = top + (6 + row * (compact ? 14 : 44)) * px;
            ctx.fillStyle = c.ink;
            ctx.textBaseline = "top";
            texts.forEach((t, k) => {
              if (k === 1) ctx.fillStyle = c.muted;
              ctx.fillText(t, x0, y0 + k * 13 * px);
            });
          }
          ctx.restore();
        },
      ],
    },
  };
}

function LinePlot({
  line,
  crystals,
  height = 320,
  compact = false,
}: {
  line: Line;
  crystals: boolean;
  height?: number;
  compact?: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const dark = useMediaQuery("(prefers-color-scheme: dark)");
  const data = useMemo(() => {
    const m = line.merged;
    const top = Math.max(...m.signal);
    return [
      m.energy,
      m.signal,
      ...(crystals ? line.crystals.map((s) => onGrid(m.energy, s, top)) : []),
    ] as uPlot.AlignedData;
  }, [line, crystals]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const plot = new uPlot(
      options(
        line,
        el.clientWidth || 600,
        dark ? COLORS.dark : COLORS.light,
        crystals,
        height,
        compact,
      ),
      data,
      el,
    );
    const observer = new ResizeObserver(() => {
      if (el.clientWidth && el.clientWidth !== plot.width)
        plot.setSize({ width: el.clientWidth, height });
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      plot.destroy();
    };
  }, [line, data, dark, crystals, height, compact]);

  return (
    <Box
      ref={box}
      sx={{
        width: "100%",
        minWidth: 0,
        "& .u-legend": { textAlign: "left", fontSize: 12, color: "text.primary" },
        "& .u-legend .u-series th": { fontWeight: 400 },
        "& .u-select": { background: dark ? "rgba(255,255,255,0.1)" : "rgba(0,0,0,0.07)" },
      }}
    />
  );
}

const OFFSETS_HEIGHT = 260;

function fmtTime(t: number): string {
  return new Date(t * 1000).toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** uPlot options for the per-run alignment chart: each run's y offset (left
 * axis, with the combined offset dashed) and its signal per 1000 frames (right
 * axis), against when the run was taken, or its run number if pal doesn't
 * know the times. */
function offsetsOptions(
  runs: RunOffset[],
  byTime: boolean,
  common: number | null,
  width: number,
  c: Colors,
): uPlot.Options {
  const font = "12px system-ui, sans-serif";
  const axis = {
    stroke: c.muted,
    font,
    labelFont: font,
    grid: { stroke: c.grid, width: 1 },
    ticks: { stroke: c.grid, width: 1 },
  };
  const point = (stroke: string) => ({
    stroke,
    width: 1,
    points: { show: true, size: 7, fill: stroke, stroke },
  });
  return {
    width,
    height: OFFSETS_HEIGHT,
    cursor: { drag: { x: true, y: false }, points: { size: 9 } },
    scales: { x: { time: byTime }, dy: {}, rate: {} },
    legend: { live: true },
    series: [
      {
        label: "Run",
        value: (_u, v, _s, i) => {
          if (i == null || v == null) return "—";
          const r = runs[i];
          return byTime && r.time != null ? `${r.label} · ${fmtTime(r.time)}` : r.label;
        },
      },
      {
        label: "y offset",
        scale: "dy",
        ...point(c.series[0]),
        value: (_u, v) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v} rows`),
      },
      {
        label: "Signal / 1000 frames",
        scale: "rate",
        ...point(c.series[2]),
        value: (_u, v) => fmtCount(v),
      },
    ],
    axes: [
      {
        ...axis,
        label: byTime ? "Time" : "Run",
        ...(byTime ? {} : { values: (_u: uPlot, s: number[]) => s.map((v) => v.toFixed(0)) }),
      },
      { ...axis, scale: "dy", label: "y offset (rows)", size: 56 },
      {
        ...axis,
        scale: "rate",
        side: 1,
        label: "photons / 1000 frames",
        size: 64,
        grid: { show: false },
        values: (_u, s) => s.map(fmtCount),
      },
    ],
    hooks: {
      // The offset the combined runs were moved to
      draw: [
        (u) => {
          if (common == null) return;
          const y = u.valToPos(common, "dy", true);
          const { left, top, width: w, height: h } = u.bbox;
          if (y < top || y > top + h) return;
          const ctx = u.ctx;
          const px = devicePixelRatio;
          ctx.save();
          ctx.strokeStyle = c.muted;
          ctx.lineWidth = px;
          ctx.setLineDash([5 * px, 4 * px]);
          ctx.beginPath();
          ctx.moveTo(left, y);
          ctx.lineTo(left + w, y);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = c.muted;
          ctx.font = `${11 * px}px system-ui, sans-serif`;
          ctx.textBaseline = "bottom";
          ctx.fillText(`combined ${common > 0 ? "+" : ""}${common}`, left + 4 * px, y - 2 * px);
          ctx.restore();
        },
      ],
    },
  };
}

function RunOffsetsPlot({ runs, common }: { runs: RunOffset[]; common: number | null }) {
  const box = useRef<HTMLDivElement>(null);
  const dark = useMediaQuery("(prefers-color-scheme: dark)");
  const byTime = runs.every((r) => r.time != null);
  const data = useMemo(() => {
    // uPlot needs x ascending
    const order = runs
      .map((r, i) => ({ r, x: byTime ? r.time! : (r.run ?? i) }))
      .sort((a, b) => a.x - b.x);
    return {
      sorted: order.map((o) => o.r),
      aligned: [
        order.map((o) => o.x),
        order.map((o) => o.r.y_offset),
        order.map((o) => (o.r.frames ? (o.r.signal / o.r.frames) * 1000 : null)),
      ] as uPlot.AlignedData,
    };
  }, [runs, byTime]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const plot = new uPlot(
      offsetsOptions(
        data.sorted,
        byTime,
        common,
        el.clientWidth || 600,
        dark ? COLORS.dark : COLORS.light,
      ),
      data.aligned,
      el,
    );
    const observer = new ResizeObserver(() => {
      if (el.clientWidth && el.clientWidth !== plot.width)
        plot.setSize({ width: el.clientWidth, height: OFFSETS_HEIGHT });
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      plot.destroy();
    };
  }, [data, byTime, common, dark]);

  return (
    <Box
      ref={box}
      sx={{
        width: "100%",
        minWidth: 0,
        "& .u-legend": { textAlign: "left", fontSize: 12, color: "text.primary" },
        "& .u-legend .u-series th": { fontWeight: 400 },
        "& .u-select": { background: dark ? "rgba(255,255,255,0.1)" : "rgba(0,0,0,0.07)" },
      }}
    />
  );
}

function statsLine(stats: Record<string, unknown>): string {
  const parts = [];
  if (typeof stats.runs_read === "number" && stats.runs_read > 1)
    parts.push(`${stats.runs_read} runs`);
  if (typeof stats.frames === "number") parts.push(`${stats.frames.toLocaleString()} frames`);
  if (typeof stats.y_offset === "number")
    parts.push(`y offset ${stats.y_offset > 0 ? "+" : ""}${stats.y_offset} rows`);
  if (typeof stats.xes_version === "string") parts.push(stats.xes_version);
  return parts.join(" · ");
}

/** A finished xes or xes_reduce job's spectra, a plot per emission line.
 * Drag to zoom in energy, double-click to zoom out; click a legend entry to
 * hide its series. */
export function XesSpectra({ jobId }: { jobId: number }) {
  const [crystals, setCrystals] = useState(false);
  const query = useQuery({
    queryKey: ["spectra", jobId],
    queryFn: () =>
      call(client.GET("/api/jobs/{job_id}/spectra", { params: { path: { job_id: jobId } } })),
    // A job's spectra don't change once it is done
    staleTime: Infinity,
  });
  return (
    <Loaded query={query}>
      {(s) =>
        s.lines.length ? (
          <>
            <Box sx={{ display: "flex", alignItems: "center", gap: 2, flexWrap: "wrap" }}>
              <Muted>
                Job {s.job_id}
                {s.label && ` · ${s.label}`} · {statsLine(s.stats)} · drag to zoom, double-click to
                reset
              </Muted>
              <FormControlLabel
                control={
                  <Switch
                    size="small"
                    checked={crystals}
                    onChange={(e) => setCrystals(e.target.checked)}
                  />
                }
                label={<Typography variant="body2">Each crystal</Typography>}
              />
            </Box>
            <Box
              sx={{
                display: "grid",
                gridTemplateColumns: { xs: "1fr", lg: "1fr 1fr" },
                gap: 2,
                mt: 1,
              }}
            >
              {s.lines.map((line) => (
                <Box key={line.tag} sx={{ minWidth: 0 }}>
                  <Typography variant="h3" sx={{ mb: 0.5 }}>
                    {line.element} {GREEK[line.emission]}
                  </Typography>
                  <LinePlot line={line} crystals={crystals} />
                </Box>
              ))}
            </Box>
            {(s.run_offsets ?? []).length > 0 && (
              <Box sx={{ mt: 2 }}>
                <Typography variant="h3" sx={{ mb: 0.5 }}>
                  Per-run alignment
                </Typography>
                <Muted>
                  Each run&apos;s own y offset, found before the runs were added, and its signal in
                  the crystals used to find it. Runs far from the rest, or with little signal, are
                  worth a look.
                </Muted>
                <RunOffsetsPlot
                  runs={s.run_offsets}
                  common={typeof s.stats.y_offset === "number" ? s.stats.y_offset : null}
                />
              </Box>
            )}
          </>
        ) : (
          <Muted>Job {s.job_id} has no spectra.</Muted>
        )
      }
    </Loaded>
  );
}

/** A finished xes_reduce job's merged lines as small plots side by side,
 * `height` pixels tall, with no controls: for the Datasets listing. */
export function XesSpectraCompact({ jobId, height }: { jobId: number; height: number }) {
  const query = useQuery({
    queryKey: ["spectra", jobId, "merged"],
    queryFn: () =>
      call(
        client.GET("/api/jobs/{job_id}/spectra", {
          params: { path: { job_id: jobId }, query: { crystals: false } },
        }),
      ),
    staleTime: Infinity,
  });
  const lines = query.data?.lines ?? [];
  const title = 18;
  return (
    <Box
      sx={{
        display: "grid",
        gridTemplateColumns: `repeat(${Math.max(lines.length, 1)}, minmax(0, 1fr))`,
        gap: 1,
        height,
      }}
    >
      {query.isError ? (
        <Muted>No spectra</Muted>
      ) : (
        lines.map((line) => (
          <Box key={line.tag} sx={{ minWidth: 0 }}>
            <Typography variant="body2" sx={{ height: title, lineHeight: `${title}px` }}>
              {line.element} {GREEK[line.emission]}
            </Typography>
            <LinePlot line={line} crystals={false} height={height - title} compact />
          </Box>
        ))
      )}
    </Box>
  );
}

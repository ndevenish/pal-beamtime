import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { SeriesViewer, type ViewerState } from "diffrant";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router";
import { apiUrl, call, client } from "../api/client";
import { JobIdLink, Link } from "../components/common";

const STORAGE_KEY = "pal-image-viewer";

const DEFAULT_STATE: ViewerState = {
  pan: { x: 0, y: 0 },
  zoom: 1,
  exposureMin: 0,
  exposureMax: 1000,
  colormap: "grayscale",
  downsampleMode: "max",
  showMask: false,
  showResolutionRings: false,
};

/** Display settings carry over between runs; the pan doesn't. */
function storedState(): ViewerState | null {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored) return { ...DEFAULT_STATE, ...JSON.parse(stored), pan: { x: 0, y: 0 } };
  } catch {
    // no storage, or not JSON
  }
  return null;
}

export default function ImageViewer() {
  const params = useParams();
  const run = Number(params.run);
  const frame = Number(params.frame ?? 1);
  const navigate = useNavigate();
  const [initial] = useState(storedState);
  const [viewerState, setViewerState] = useState<ViewerState>(initial ?? DEFAULT_STATE);
  // Without saved settings, set the exposure from the first image
  const [autoExposure] = useState(initial ? 0 : 1);

  const series = useQuery({
    queryKey: ["images", run],
    queryFn: () => call(client.GET("/api/runs/{run}/images", { params: { path: { run } } })),
  });
  // The geometry shown in the header; diffrant fetches its own copy per frame
  const meta = useQuery({
    queryKey: ["images", run, frame, "metadata"],
    queryFn: () =>
      call(
        client.GET("/api/runs/{run}/images/{frame}/metadata", {
          params: { path: { run, frame } },
        }),
      ),
    enabled: series.isSuccess,
  });

  // Frames with an indexing solution in the newest finished integrate
  const indexed = useQuery({
    queryKey: ["images", run, "indexed"],
    queryFn: () =>
      call(client.GET("/api/runs/{run}/images/indexed", { params: { path: { run } } })),
  });
  const markedFrames = useMemo(
    () => (indexed.data?.job_id != null ? indexed.data.frames.map((f) => f.frame) : undefined),
    [indexed.data],
  );
  const lattices = indexed.data?.frames.find((f) => f.frame === frame)?.lattices ?? [];

  useEffect(() => {
    document.title = `Run ${run}: ${frame}`;
  }, [run, frame]);

  const onViewerStateChange = useCallback((state: ViewerState) => {
    setViewerState(state);
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {
      // no storage: settings last for this page only
    }
  }, []);
  const onFrameChange = useCallback(
    (f: number) => navigate(`/runs/${run}/images/${f}`, { replace: true }),
    [navigate, run],
  );
  const getFrameUrls = useCallback(
    (f: number) => ({
      imageUrl: apiUrl(`/api/runs/${run}/images/${f}`),
      metadataUrl: apiUrl(`/api/runs/${run}/images/${f}/metadata`),
    }),
    [run],
  );

  const m = meta.data;
  return (
    <Box sx={{ height: "100vh", display: "flex", flexDirection: "column" }}>
      <Box
        sx={{
          px: 1.5,
          py: 0.5,
          display: "flex",
          gap: 2,
          alignItems: "baseline",
          whiteSpace: "nowrap",
          bgcolor: "#1a1a1a",
          color: "#ccc",
          typography: "body2",
        }}
      >
        <Link to={`/runs/${run}`} sx={{ color: "#8cf" }}>
          ← Run {run}
        </Link>
        {m && (
          <span>
            {m.panel_distance_mm.toFixed(1)} mm ({m.distance_source}) ·{" "}
            {m.wavelength ? `${m.wavelength.toFixed(4)} Å` : "no wavelength"} · beam{" "}
            {m.beam_center[0].toFixed(1)}, {m.beam_center[1].toFixed(1)} px
            {m.beam_center_source !== m.distance_source && ` (${m.beam_center_source})`}
          </span>
        )}
        {m?.mask && <span title={m.mask}>mask {m.mask.split("/").pop()}</span>}
        {lattices.length > 0 && (
          <span>
            {lattices
              .map(
                (l) => `${l.unit_cell.map((x) => x.toFixed(1)).join(" ")} ${l.space_group ?? ""}`,
              )
              .join("; ")}
            {indexed.data?.job_id != null && (
              <>
                {" "}
                · job <JobIdLink jobId={indexed.data.job_id} sx={{ color: "#8cf" }} />
              </>
            )}
          </span>
        )}
        {series.data && (
          <Box
            component="span"
            title={series.data.path}
            sx={{
              fontFamily: "monospace",
              overflow: "hidden",
              textOverflow: "ellipsis",
              direction: "rtl",
            }}
          >
            {/* LRM: keeps the leading / at the start in the rtl box */}
            {"\u200e" + series.data.path}
          </Box>
        )}
      </Box>
      <Box sx={{ flex: 1, minHeight: 0, position: "relative" }}>
        {series.isError ? (
          <Alert severity="error" sx={{ m: 2 }}>
            {String(series.error)}
          </Alert>
        ) : series.data ? (
          <SeriesViewer
            seriesInfo={{ name: `Run ${run}`, frameCount: series.data.frame_count }}
            getFrameUrls={getFrameUrls}
            currentFrame={frame}
            onFrameChange={onFrameChange}
            viewerState={viewerState}
            onViewerStateChange={onViewerStateChange}
            autoExposureTrigger={autoExposure}
            markedFrames={markedFrames}
            markedLabel="Indexed"
          />
        ) : (
          <Typography sx={{ m: 2 }}>Loading…</Typography>
        )}
      </Box>
    </Box>
  );
}

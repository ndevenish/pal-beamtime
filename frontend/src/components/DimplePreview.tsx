import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import Box from "@mui/material/Box";
import ButtonBase from "@mui/material/ButtonBase";
import CircularProgress from "@mui/material/CircularProgress";
import IconButton from "@mui/material/IconButton";
import Popover from "@mui/material/Popover";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { DimplePreviews, MolviewMessage } from "../molview/main";
import { apiUrl, CSRF_HEADERS, visit } from "../api/client";
import { JobIdLink } from "./common";

/** The preview's side, in CSS pixels. */
export const DIMPLE_PREVIEW_SIZE = 200;
// A snapshot that hasn't arrived by then failed (GemmiMol reports load
// errors only in its own HUD)
const SNAPSHOT_TIMEOUT_MS = 120_000;

let pending: Promise<unknown> = Promise.resolve();

/** The structure viewers' query: the job, and the visit it is in. */
function viewerQuery(job: number): string {
  const query = new URLSearchParams({ job: String(job) });
  if (visit) query.set("visit", visit);
  return query.toString();
}

/** Render a dimple job's view of its best blob in a hidden molview page,
 * one at a time (each is a WebGL context and a few MB of maps), and
 * resolve with both PNG data URLs. */
function snapshot(job: number): Promise<DimplePreviews> {
  const run = () =>
    new Promise<DimplePreviews>((resolve, reject) => {
      const iframe = document.createElement("iframe");
      const done = () => {
        window.removeEventListener("message", onMessage);
        clearTimeout(timer);
        iframe.remove();
      };
      const onMessage = (e: MessageEvent<MolviewMessage>) => {
        if (e.origin !== location.origin || e.source !== iframe.contentWindow) return;
        if (e.data?.source !== "pal-molview") return;
        done();
        if (e.data.images) resolve(e.data.images);
        else reject(new Error(e.data.error ?? "No image"));
      };
      const timer = setTimeout(() => {
        done();
        reject(new Error("The structure took too long to load"));
      }, SNAPSHOT_TIMEOUT_MS);
      window.addEventListener("message", onMessage);
      iframe.src = `/molview.html?${viewerQuery(job)}&snapshot`;
      iframe.title = "structure snapshot";
      iframe.setAttribute("aria-hidden", "true");
      // On screen but invisible: browsers may stop drawing iframes that are
      // scrolled out of view
      Object.assign(iframe.style, {
        position: "fixed",
        left: "0",
        top: "0",
        width: `${DIMPLE_PREVIEW_SIZE}px`,
        height: `${DIMPLE_PREVIEW_SIZE}px`,
        border: "0",
        opacity: "0",
        pointerEvents: "none",
        zIndex: "-1",
      });
      document.body.append(iframe);
    });
  const result = pending.then(run, run);
  pending = result.catch(() => undefined);
  return result;
}

async function loadPreviews(job: number): Promise<DimplePreviews> {
  const url = (theme: keyof DimplePreviews) =>
    apiUrl(`/api/jobs/${job}/dimple/previews/${theme}.png`);
  const saved = async (theme: keyof DimplePreviews) => {
    const response = await fetch(url(theme));
    if (!response.ok) return undefined;
    await response.blob();
    return url(theme);
  };
  const [dark, light] = await Promise.all([
    saved("dark").catch(() => undefined),
    saved("light").catch(() => undefined),
  ]);
  if (dark && light) return { dark, light };

  const images = await snapshot(job);
  for (const theme of ["dark", "light"] as const) {
    if (theme === "dark" ? dark : light) continue;
    void fetch(images[theme])
      .then((response) => response.blob())
      .then((blob) => fetch(url(theme), { method: "PUT", body: blob, headers: CSRF_HEADERS }))
      .catch(() => undefined);
  }
  return { dark: dark ?? images.dark, light: light ?? images.light };
}

/** A square snapshot of a dimple job's best blob, 2mFo-DFc and mFo-DFc
 * maps; clicking it opens the structure viewer in a popover. */
export function DimplePreview({ jobId, title }: { jobId: number; title: string }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const image = useQuery({
    queryKey: ["dimple-snapshot", jobId],
    queryFn: () => loadPreviews(jobId),
    // A job's output never changes
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
    meta: { live: false },
  });
  // Moorhen's threaded WebAssembly requires a cross-origin isolated page.
  const viewer = `/${window.crossOriginIsolated ? "moorhen" : "molview"}.html?${viewerQuery(jobId)}`;
  return (
    <>
      <ButtonBase
        onClick={(e) => setAnchor(e.currentTarget)}
        title={`${title}: open the structure viewer`}
        sx={{
          width: DIMPLE_PREVIEW_SIZE,
          height: DIMPLE_PREVIEW_SIZE,
          flexShrink: 0,
          bgcolor: "#000",
          color: "#ccc",
          borderRadius: 1,
          overflow: "hidden",
        }}
      >
        {image.data ? (
          <Box
            component="img"
            src={image.data.dark}
            alt={`${title}: dimple's best blob`}
            sx={{ width: "100%", height: "100%", display: "block" }}
          />
        ) : image.isError ? (
          <Typography variant="body2" sx={{ p: 1 }}>
            No preview: {String(image.error instanceof Error ? image.error.message : image.error)}
            <br />
            Click to open the viewer
          </Typography>
        ) : (
          <CircularProgress size={28} color="inherit" />
        )}
      </ButtonBase>
      <Popover
        open={anchor !== null}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "top", horizontal: "right" }}
        transformOrigin={{ vertical: "top", horizontal: "right" }}
      >
        <Box sx={{ display: "flex", alignItems: "center", gap: 1, px: 1.5, py: 0.5 }}>
          <Typography variant="body2" sx={{ flexGrow: 1 }}>
            {title} · dimple job <JobIdLink jobId={jobId} onClick={() => setAnchor(null)} />
            {window.crossOriginIsolated ? "" : " · H for help"}
          </Typography>
          <IconButton
            size="small"
            href={viewer}
            target="_blank"
            rel="noreferrer"
            aria-label="Open in a new tab"
            title="Open in a new tab"
          >
            <OpenInNewIcon fontSize="small" />
          </IconButton>
        </Box>
        <Box
          component="iframe"
          src={viewer}
          title={`${title} structure viewer`}
          // Keys go to the viewer from the start
          onLoad={(e: React.SyntheticEvent<HTMLIFrameElement>) => e.currentTarget.focus()}
          sx={{
            display: "block",
            border: 0,
            width: "min(960px, calc(100vw - 48px))",
            height: "min(720px, calc(100vh - 120px))",
          }}
        />
      </Popover>
    </>
  );
}

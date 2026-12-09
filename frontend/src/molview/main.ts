/**
 * A dimple result in GemmiMol (UglyMol's successor): the refined model with
 * its 2mFo-DFc and mFo-DFc maps, centred on find-blobs' best blob.
 *
 * Its own page (molview.html), shown in an iframe: GemmiMol has no way to
 * dispose of a viewer (it keeps window listeners and a WebGL context), and
 * dropping the iframe frees all of it. `?job=ID` is the downstream job;
 * `&blob=N` picks a blob (from 0); `&snapshot` renders light and dark previews without
 * controls and posts them to the parent as PNG data URLs (see
 * components/DimplePreview.tsx).
 */
import { load_maps_from_mtz, Viewer } from "gemmimol/gemmimol.js";
import Gemmi from "gemmimol/vendor/wasm/gemmi.js";
import type { components } from "../api/schema";
import { limitDictionaryFetches } from "./dictionaryFetch";
import { apiBase } from "./api";

type Dimple = components["schemas"]["DimpleResult"];
type Num3 = [number, number, number];

export type DimplePreviews = Record<"dark" | "light", string>;

export type MolviewMessage = {
  source: "pal-molview";
  job: number;
  images?: DimplePreviews;
  error?: string;
};

const params = new URLSearchParams(location.search);
const job = Number(params.get("job"));
const snapshot = params.has("snapshot");
const firstBlob = Number(params.get("blob") ?? 0);
// Å across the view's height: about Coot's dimple blob view in the window,
// closer in the small preview
const VIEW_SPAN = snapshot ? 24 : 32;

function post(message: Omit<MolviewMessage, "source" | "job">) {
  if (window.parent !== window) {
    window.parent.postMessage({ source: "pal-molview", job, ...message }, location.origin);
  }
}

function blobChooser(viewer: Viewer, d: Dimple) {
  const el = document.getElementById("blobs");
  if (!el || !d.blobs.length) return;
  const select = document.createElement("select");
  d.blobs.forEach((b, i) => {
    const score = b.score === null ? "" : ` (score ${b.score.toFixed(1)})`;
    select.add(new Option(`Blob ${i + 1}${score}`, String(i)));
  });
  select.add(new Option("Model centre", ""));
  select.value = String(Math.min(firstBlob, d.blobs.length - 1));
  select.addEventListener("change", () => {
    const blob = d.blobs[Number(select.value)];
    viewer.recenter(select.value === "" ? undefined : (blob.xyz as Num3), undefined, 30);
    select.blur(); // give the keys back to the viewer
  });
  el.append(select);
}

/** Once the camera has arrived, capture both color schemes. */
function sendSnapshot(viewer: Viewer) {
  let frames = 0;
  const step = () => {
    if (viewer.controls.is_moving() && ++frames < 120) {
      requestAnimationFrame(step);
      return;
    }
    // Read straight after drawing, before the browser clears the buffer
    viewer.render();
    const canvas = viewer.renderer!.domElement;
    const dark = canvas.toDataURL("image/png");
    viewer.config.color_scheme = "coot light";
    viewer.set_colors();
    viewer.render();
    const light = canvas.toDataURL("image/png");
    post({ images: { dark, light } });
  };
  requestAnimationFrame(step);
}

async function main() {
  limitDictionaryFetches();
  if (snapshot) document.body.classList.add("snapshot");
  const r = await fetch(`${apiBase()}/jobs/${job}/dimple`);
  if (!r.ok) throw new Error(`No dimple result for job ${job} (${r.status})`);
  const d = (await r.json()) as Dimple;
  if (!d.files.includes("final.pdb") || !d.files.includes("final.mtz")) {
    throw new Error("dimple wrote no final.pdb and final.mtz");
  }
  document.title = `${d.target.replace(/^product:/, "")} · dimple job ${job}`;
  // It fetches gemmi.wasm next to this page (vite.config.ts puts it there)
  const gemmi = await Gemmi();
  const viewer = new Viewer({
    viewer: "viewer",
    hud: snapshot ? null : "hud",
    help: snapshot ? null : "help",
    gemmi,
    viewer_mode: "viewer",
  });
  if (!viewer.renderer) throw new Error("No WebGL in this browser");
  viewer.camera.zoom = viewer.camera.right / (VIEW_SPAN / 2);
  viewer.update_camera();
  const blob = d.blobs[Math.min(firstBlob, d.blobs.length - 1)];
  const base = `${apiBase()}/jobs/${job}/dimple`;
  viewer.load_model(`${base}/final.pdb`, { center: blob?.xyz as Num3 | undefined }, () => {
    load_maps_from_mtz(
      gemmi,
      viewer,
      `${base}/final.mtz`,
      ["FWT", "PHWT", "DELFWT", "PHDELWT"],
      () => {
        if (snapshot) sendSnapshot(viewer);
        else blobChooser(viewer, d);
      },
    );
  });
}

main().catch((e: unknown) => {
  const message = e instanceof Error ? e.message : String(e);
  const hud = document.getElementById("hud");
  if (hud) hud.textContent = message;
  post({ error: message });
});

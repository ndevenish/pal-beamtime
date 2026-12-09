import type { MoorhenInstance, MoorhenWebComponent } from "moorhen/web-component";
import type { components } from "../api/schema";
import { limitDictionaryFetches } from "./dictionaryFetch";
import { apiBase } from "./api";

const status = document.querySelector<HTMLParagraphElement>("#status")!;
const controls = document.querySelector<HTMLLabelElement>("#blob-controls")!;
const select = document.querySelector<HTMLSelectElement>("#blobs")!;

async function main() {
  limitDictionaryFetches();
  const params = new URLSearchParams(location.search);
  const job = Number(params.get("job"));
  const base = `${apiBase()}/jobs/${job}/dimple`;
  const response = await fetch(base);
  if (!response.ok) throw new Error(`No dimple result for job ${job} (${response.status})`);
  const result = (await response.json()) as components["schemas"]["DimpleResult"];
  if (!result.files.includes("final.pdb") || !result.files.includes("final.mtz")) {
    throw new Error("Dimple did not write both final.pdb and final.mtz");
  }
  document.title = `${result.target.replace(/^product:/, "")} · dimple job ${job} · Moorhen`;

  const { registerMoorhenWebComponent } = await import("moorhen/web-component");
  registerMoorhenWebComponent();
  const viewer = document.createElement("moorhen-web-component") as MoorhenWebComponent;
  viewer.urlPrefix = "/MoorhenAssets";
  viewer.viewOnly = true;
  viewer.disableFileUploads = true;
  viewer.allowScripting = false;
  document.body.append(viewer);

  // The worker may fail before the component can signal readiness.
  const startup = AbortSignal.timeout(60_000);
  const instance = await new Promise<MoorhenInstance>((resolve, reject) => {
    startup.addEventListener("abort", () => reject(new Error("Moorhen took too long to start")), {
      once: true,
    });
    void viewer.getMoorhenInstance().then(resolve, reject);
  });
  if (result.sequence) {
    // The same target sequence state Moorhen uses for MrParse alignments.
    instance.dispatch({ type: "mrParse/setTargetSequence", payload: result.sequence });
    const sequence = document.querySelector<HTMLDetailsElement>("#sequence")!;
    sequence.querySelector("code")!.textContent = result.sequence;
    sequence.hidden = false;
  }
  const [model] = await instance.files.loadFiles(`${location.origin}${base}/final.pdb`);
  if (!model) throw new Error("Moorhen could not load final.pdb");
  const maps = await instance.files.loadMtz(new URL(`${base}/final.mtz`, location.origin), [
    { name: "2mFo−DFc", columns: { F: "FWT", PHI: "PHWT" }, active: true },
    { name: "mFo−DFc", columns: { F: "DELFWT", PHI: "PHDELWT" }, isDifference: true },
  ]);
  if (maps.length !== 2) throw new Error("Moorhen could not load both density maps");

  if (result.blobs.length) {
    result.blobs.forEach((blob, i) => {
      const score = blob.score === null ? "" : ` (score ${blob.score.toFixed(1)})`;
      select.add(new Option(`Blob ${i + 1}${score}`, String(i)));
    });
    select.add(new Option("Model centre", ""));
    const requested = Number(params.get("blob"));
    const initial = Number.isInteger(requested) && requested >= 0 ? requested : 0;
    select.value = String(Math.min(initial, result.blobs.length - 1));
    const centre = async () => {
      if (select.value === "") {
        await instance.getMolecule(model.uniqueID).centreOn();
      } else {
        const [x, y, z] = result.blobs[Number(select.value)].xyz;
        instance.centerOnCoordinate(x, y, z);
      }
    };
    await centre();
    select.addEventListener("change", () => {
      void centre().catch(showError);
    });
    controls.hidden = false;
  }
  status.hidden = true;
}

function showError(error: unknown) {
  status.textContent = error instanceof Error ? error.message : String(error);
  status.hidden = false;
}

void main().catch(showError);

// The parts of GemmiMol's UMD bundle that molview uses (the package ships
// only its TypeScript source, which isn't checked under our settings).
declare module "gemmimol/gemmimol.js" {
  import type { MainModule } from "gemmimol/vendor/wasm/gemmi.js";

  type Num3 = [number, number, number];

  export class Viewer {
    constructor(options: Record<string, unknown>);
    renderer: { domElement: HTMLCanvasElement } | null;
    config: { color_scheme: string };
    set_colors(): void;
    camera: { zoom: number; right: number };
    controls: { is_moving(): boolean };
    update_camera(): void;
    render(): void;
    request_render(): void;
    hud(text?: string, type?: string): void;
    recenter(xyz?: Num3, cam?: Num3, steps?: number): void;
    load_model(
      url: string,
      options?: { center?: Num3; gemmi?: MainModule },
      callback?: () => void,
    ): void;
  }

  export function load_maps_from_mtz(
    gemmi: MainModule,
    viewer: Viewer,
    url: string,
    labels?: string[],
    callback?: () => void,
  ): void;
}

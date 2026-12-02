import { BrowserWindow } from "electron";
import { promises as fs } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

/**
 * Runs the reference viewer harness (harness.html) in a hidden window on this
 * machine's GPU, against the optimised GLB. Writes thumbnail.webp and
 * regression.png and returns the viewer metrics for the quality gate.
 */
export interface ViewerMetrics {
  ok: boolean;
  message?: string;
  gpu: string;
  softwareRenderer: boolean;
  fps: number | null;
  frameMsP95: number | null;
  maxDrawCalls: number;
  maxTriangles: number;
  textureMemoryBytes: number;
  loadMs: number;
  lightmaps: number;
  views: Array<{ id: string; room: number; drawCalls: number; triangles: number; meanRgb: number[]; tile: number[] }>;
  sheetTile: [number, number, number];
}

export function dataUrlBytes(url: string): Buffer {
  const comma = url.indexOf(",");
  return Buffer.from(url.slice(comma + 1), "base64");
}

export async function runViewerHarness(harnessHtml: string, glbPath: string, outDir: string, timeoutMs = 180_000): Promise<ViewerMetrics> {
  const win = new BrowserWindow({
    show: false,
    width: 1280,
    height: 720,
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: false },
  });
  try {
    await win.loadFile(harnessHtml, { query: { glb: pathToFileURL(glbPath).href } });
    const deadline = Date.now() + timeoutMs;
    let result: (ViewerMetrics & { thumbnail?: string; regression?: string }) | null = null;
    while (Date.now() < deadline) {
      result = await win.webContents.executeJavaScript("window.__HARNESS_RESULT ?? null");
      if (result) break;
      await new Promise((r) => setTimeout(r, 500));
    }
    if (!result) throw new Error("Viewer harness timed out.");
    if (!result.ok) throw new Error(`Viewer harness: ${result.message}`);
    if (result.thumbnail) await fs.writeFile(path.join(outDir, "thumbnail.webp"), dataUrlBytes(result.thumbnail));
    if (result.regression) await fs.writeFile(path.join(outDir, "regression.png"), dataUrlBytes(result.regression));
    const { thumbnail: _t, regression: _r, ...metrics } = result;
    await fs.writeFile(path.join(outDir, "viewer_metrics.json"), JSON.stringify(metrics, null, 2));
    return metrics;
  } finally {
    win.destroy();
  }
}

import { promises as fs } from "node:fs";
import path from "node:path";
import { JobError } from "../shared/errors";
import type { LightingPreset, QualityTier, RendererPin } from "../shared/types";
import { runProcess } from "./processes";
import { checkPin, detectBlenderVersion, requirePin } from "./rendererVersions";

/**
 * Headless Blender: a separate process started with --factory-startup -b, so
 * no user add-ons or preferences can change the output. The build script
 * (blender/build_scene.py) consumes scene_spec.json and writes the optimised
 * scene.glb, thumbnail.webp, validation.json and regression renders. Its last
 * stdout line is `CRESTON_RESULT {json}`.
 */
export interface BlenderBuildInput {
  pin: RendererPin;
  scriptsDir: string; // folder holding build_scene.py and materials/
  sceneSpecPath: string;
  engineGlbPath: string; // the engine's unbaked scene.glb (geometry + furniture)
  outDir: string;
  lightingPreset: LightingPreset;
  materialPack: string;
  qualityTier: QualityTier;
  previousDir?: string | null;
  onLine?: (line: string) => void;
  signal?: AbortSignal;
  timeoutMs?: number;
}

export interface BlenderBuildResult {
  passed: boolean;
  outputs: Record<string, string>;
  validation: Record<string, unknown>;
  blenderVersion: string;
}

export const RESULT_PREFIX = "CRESTON_RESULT ";

export function blenderArgs(input: BlenderBuildInput): string[] {
  const args = [
    "--factory-startup",
    "-b",
    "--python-exit-code",
    "3",
    "--python",
    path.join(input.scriptsDir, "build_scene.py"),
    "--",
    "--spec",
    input.sceneSpecPath,
    "--engine-glb",
    input.engineGlbPath,
    "--out",
    input.outDir,
    "--preset",
    input.lightingPreset,
    "--material-pack",
    input.materialPack,
    "--tier",
    input.qualityTier,
    "--expect-version",
    input.pin.version,
  ];
  if (input.previousDir) args.push("--previous", input.previousDir);
  return args;
}

export function parseResult(stdout: string): Record<string, unknown> | null {
  const lines = stdout.split(/\r?\n/).filter((l) => l.startsWith(RESULT_PREFIX));
  if (!lines.length) return null;
  try {
    return JSON.parse(lines[lines.length - 1].slice(RESULT_PREFIX.length));
  } catch {
    return null;
  }
}

export async function runBlenderBuild(input: BlenderBuildInput): Promise<BlenderBuildResult> {
  const check = await checkPin("Blender", input.pin, detectBlenderVersion);
  requirePin(check);
  await fs.mkdir(input.outDir, { recursive: true });
  const res = await runProcess(input.pin.executable, blenderArgs(input), {
    cwd: input.scriptsDir,
    timeoutMs: input.timeoutMs ?? 60 * 60_000,
    onLine: (line) => input.onLine?.(line),
    signal: input.signal,
  });
  if (res.cancelled) throw new JobError("RENDERER_FAILED", "Blender build was cancelled.");
  if (res.timedOut) throw new JobError("RENDERER_FAILED", "Blender build timed out.");
  const result = parseResult(res.stdout);
  if (!result) {
    throw new JobError("RENDERER_FAILED", `Blender exited with code ${res.code} and no result.`, {
      stderr: res.stderr.slice(-2000),
    });
  }
  const validation = (result.validation as Record<string, unknown>) ?? {};
  const passed = result.passed === true && res.code === 0;
  if (!passed && result.error_code === "VALIDATION_MISMATCH") {
    throw new JobError("VALIDATION_MISMATCH", String(result.message ?? "Blender scene does not match the plan."), validation);
  }
  if (res.code !== 0 && !passed) {
    throw new JobError("RENDERER_FAILED", String(result.message ?? `Blender exited with code ${res.code}.`), validation);
  }
  return {
    passed,
    outputs: (result.outputs as Record<string, string>) ?? {},
    validation,
    blenderVersion: check.installed ?? input.pin.version,
  };
}

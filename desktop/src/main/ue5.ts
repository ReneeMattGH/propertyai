import { promises as fs } from "node:fs";
import path from "node:path";
import { JobError } from "../shared/errors";
import type { RendererPin } from "../shared/types";
import { runProcess } from "./processes";
import { checkPin, detectUe5Version, requirePin } from "./rendererVersions";

/**
 * Premium path. UE5 is never embedded: UnrealEditor-Cmd runs the fixed
 * CrestonTemplate project with -run=pythonscript on ue5/creston_import.py,
 * which reads the same scene_spec.json. A Blender build never waits on this,
 * and the founder may still build UE5 scenes by hand (see ue5/README.md).
 */
export interface Ue5BuildInput {
  pin: RendererPin & { projectTemplate: string };
  scriptsDir: string; // folder holding ue5/creston_import.py
  sceneSpecPath: string;
  glbPath: string;
  outDir: string;
  delivery: "packaged" | "pixel_streaming";
  onLine?: (line: string) => void;
  signal?: AbortSignal;
}

export function ue5Args(input: Ue5BuildInput): string[] {
  const script = path.join(input.scriptsDir, "creston_import.py");
  const scriptArgs = [
    `--spec=${input.sceneSpecPath}`,
    `--glb=${input.glbPath}`,
    `--out=${input.outDir}`,
    `--delivery=${input.delivery}`,
    `--expect-version=${input.pin.version}`,
  ].join(" ");
  return [
    input.pin.projectTemplate,
    "-run=pythonscript",
    `-script="${script} ${scriptArgs}"`,
    "-unattended",
    "-nopause",
    "-nosplash",
    "-stdout",
    "-FullStdOutLogOutput",
  ];
}

export async function runUe5Build(input: Ue5BuildInput): Promise<{ outputs: Record<string, string>; version: string }> {
  const check = await checkPin("UE5", input.pin, detectUe5Version);
  requirePin(check);
  try {
    await fs.access(input.pin.projectTemplate);
  } catch {
    throw new JobError("RENDERER_FAILED", `UE5 project template not found at ${input.pin.projectTemplate}.`);
  }
  await fs.mkdir(input.outDir, { recursive: true });
  const res = await runProcess(input.pin.executable, ue5Args(input), {
    timeoutMs: 3 * 60 * 60_000,
    onLine: (l) => input.onLine?.(l),
    signal: input.signal,
  });
  const marker = res.stdout.split(/\r?\n/).reverse().find((l) => l.includes("CRESTON_RESULT "));
  if (res.code !== 0 || !marker) {
    throw new JobError("RENDERER_FAILED", `UE5 build failed (code ${res.code}).`, { stderr: res.stderr.slice(-2000) });
  }
  const result = JSON.parse(marker.slice(marker.indexOf("CRESTON_RESULT ") + 15)) as { outputs?: Record<string, string> };
  return { outputs: result.outputs ?? {}, version: check.installed ?? input.pin.version };
}

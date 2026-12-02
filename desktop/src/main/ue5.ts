import { promises as fs } from "node:fs";
import path from "node:path";
import { JobError } from "../shared/errors";
import type { RendererPin } from "../shared/types";
import { runProcess } from "./processes";
import { checkPin, detectUe5Version, requirePin } from "./rendererVersions";

/**
 * Premium path. UE5 is never embedded: UnrealEditor-Cmd runs on a per-job
 * copy of the fixed CrestonTemplate project with -run=pythonscript on
 * ue5/creston_import.py, which reads the same scene_spec.json and imports the
 * same Blender-built GLB as the web scene. A Blender build never waits on
 * this, and the founder may still build UE5 scenes by hand (ue5/README.md).
 *
 *   packaged         -> RunUAT BuildCookRun, archived and zipped: ue5_build.zip
 *   pixel_streaming  -> ue5_stream.json (the stream host is operated separately)
 */
export type Ue5Delivery = "packaged" | "pixel_streaming";

export interface Ue5BuildInput {
  pin: RendererPin & { projectTemplate: string };
  scriptsDir: string; // folder holding ue5/creston_import.py
  sceneSpecPath: string;
  glbPath: string;
  validationPath?: string | null;
  outDir: string;
  delivery: Ue5Delivery;
  streamUrl?: string | null;
  onLine?: (line: string) => void;
  signal?: AbortSignal;
}

export interface Ue5BuildResult {
  outputs: Record<string, string>;
  version: string;
  level: string;
  manifest: Record<string, unknown>;
}

const HOUR = 60 * 60_000;

export function ue5Args(input: Ue5BuildInput, projectFile: string): string[] {
  const script = path.join(input.scriptsDir, "creston_import.py");
  const scriptArgs = [
    `--spec=${input.sceneSpecPath}`,
    `--glb=${input.glbPath}`,
    ...(input.validationPath ? [`--validation=${input.validationPath}`] : []),
    `--out=${input.outDir}`,
    `--delivery=${input.delivery}`,
    `--expect-version=${input.pin.version}`,
    ...(input.streamUrl ? [`--stream-url=${input.streamUrl}`] : []),
  ].join(" ");
  return [
    projectFile,
    "-run=pythonscript",
    `-script="${script} ${scriptArgs}"`,
    "-unattended",
    "-nopause",
    "-nosplash",
    "-stdout",
    "-FullStdOutLogOutput",
  ];
}

/** Engine root from the pinned UnrealEditor-Cmd path (…/Engine/Binaries/Win64/UnrealEditor-Cmd.exe). */
export function engineRoot(executable: string): string {
  return path.resolve(path.dirname(executable), "..", "..");
}

export function runUatPath(executable: string): string {
  const batch = process.platform === "win32" ? "RunUAT.bat" : "RunUAT.sh";
  return path.join(engineRoot(executable), "Build", "BatchFiles", batch);
}

export function packageArgs(projectFile: string, archiveDir: string, level: string): string[] {
  return [
    "BuildCookRun",
    `-project=${projectFile}`,
    "-noP4",
    "-platform=Win64",
    "-clientconfig=Shipping",
    "-build",
    "-cook",
    `-map=${level}`,
    "-stage",
    "-pak",
    "-iostore",
    "-package",
    "-archive",
    `-archivedirectory=${archiveDir}`,
    "-unattended",
    "-utf8output",
  ];
}

/** Copies the fixed template so a build never changes it, and builds never share state. */
export async function copyTemplate(templateProject: string, workDir: string): Promise<string> {
  const src = path.dirname(templateProject);
  const dest = path.join(workDir, "project");
  await fs.rm(dest, { recursive: true, force: true });
  await fs.cp(src, dest, {
    recursive: true,
    filter: (p) => !/(^|[\\/])(Intermediate|Saved|DerivedDataCache|Binaries)([\\/]|$)/.test(path.relative(src, p)),
  });
  return path.join(dest, path.basename(templateProject));
}

function resultLine(stdout: string): Record<string, unknown> | null {
  const marker = stdout.split(/\r?\n/).reverse().find((l) => l.includes("CRESTON_RESULT "));
  if (!marker) return null;
  try {
    return JSON.parse(marker.slice(marker.indexOf("CRESTON_RESULT ") + 15)) as Record<string, unknown>;
  } catch {
    return null;
  }
}

export async function runUe5Build(input: Ue5BuildInput): Promise<Ue5BuildResult> {
  const check = await checkPin("UE5", input.pin, detectUe5Version);
  requirePin(check);
  try {
    await fs.access(input.pin.projectTemplate);
  } catch {
    throw new JobError("RENDERER_FAILED", `UE5 project template not found at ${input.pin.projectTemplate}.`);
  }
  await fs.mkdir(input.outDir, { recursive: true });
  const projectFile = await copyTemplate(input.pin.projectTemplate, input.outDir);

  const res = await runProcess(input.pin.executable, ue5Args(input, projectFile), {
    timeoutMs: 2 * HOUR,
    onLine: (l) => input.onLine?.(l),
    signal: input.signal,
  });
  const result = resultLine(res.stdout);
  if (!result || result.ok !== true) {
    const code = result?.code === "VALIDATION_MISMATCH" ? "VALIDATION_MISMATCH" : "RENDERER_FAILED";
    throw new JobError(code, String(result?.message ?? `UE5 import failed (code ${res.code}).`), { stderr: res.stderr.slice(-2000) });
  }
  const outputs = { ...((result.outputs as Record<string, string>) ?? {}) };
  const level = String(result.level);
  const manifestPath = outputs["ue5_manifest.json"];
  const manifest = manifestPath ? (JSON.parse(await fs.readFile(manifestPath, "utf8")) as Record<string, unknown>) : {};

  if (input.delivery === "packaged") {
    const archive = path.join(input.outDir, "archive");
    const pkg = await runProcess(runUatPath(input.pin.executable), packageArgs(projectFile, archive, level), {
      timeoutMs: 3 * HOUR,
      onLine: (l) => input.onLine?.(l),
      signal: input.signal,
    });
    if (pkg.code !== 0) throw new JobError("RENDERER_FAILED", `UE5 packaging failed (code ${pkg.code}).`, { stderr: pkg.stderr.slice(-2000) });
    const zip = path.join(input.outDir, "ue5_build.zip");
    await fs.rm(zip, { force: true });
    // bsdtar ships with Windows 10+; -a picks the zip format from the extension.
    const tar = await runProcess("tar", ["-a", "-c", "-f", zip, "-C", archive, "."], { timeoutMs: HOUR, signal: input.signal });
    if (tar.code !== 0) throw new JobError("RENDERER_FAILED", "Could not zip the packaged build.", { stderr: tar.stderr.slice(-2000) });
    outputs["ue5_build.zip"] = zip;
  } else if (!outputs["ue5_stream.json"]) {
    throw new JobError("RENDERER_FAILED", "UE5 import wrote no ue5_stream.json.");
  }
  return { outputs, version: check.installed ?? input.pin.version, level, manifest };
}

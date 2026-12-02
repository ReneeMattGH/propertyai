import { promises as fs } from "node:fs";
import path from "node:path";
import { JobError } from "../shared/errors";
import { parseVersion, sameVersion } from "../shared/semver";
import type { RendererPin } from "../shared/types";
import { runProcess } from "./processes";

/**
 * Version gates. A build refuses to start unless the installed Blender (and,
 * for premium scenes, UE5) is exactly the pinned version.
 */
export async function detectBlenderVersion(executable: string): Promise<string> {
  const res = await runProcess(executable, ["--factory-startup", "-b", "--version"], { timeoutMs: 60_000 });
  const match = /Blender\s+(\d+\.\d+\.\d+)/.exec(res.stdout + res.stderr);
  if (!match) throw new Error(`Could not read a version from ${executable}.`);
  return match[1];
}

/** UE5 writes Engine/Build/Build.version next to the binaries. */
export async function detectUe5Version(executable: string): Promise<string> {
  // .../Engine/Binaries/Win64/UnrealEditor-Cmd.exe -> .../Engine/Build/Build.version
  const engineDir = path.resolve(path.dirname(executable), "..", "..");
  const file = path.join(engineDir, "Build", "Build.version");
  const raw = JSON.parse(await fs.readFile(file, "utf8")) as {
    MajorVersion: number;
    MinorVersion: number;
    PatchVersion: number;
  };
  return `${raw.MajorVersion}.${raw.MinorVersion}.${raw.PatchVersion}`;
}

export interface VersionCheck {
  ok: boolean;
  installed: string | null;
  pinned: string;
  message: string;
}

export async function checkPin(
  name: "Blender" | "UE5",
  pin: RendererPin,
  detect: (exe: string) => Promise<string>,
): Promise<VersionCheck> {
  try {
    await fs.access(pin.executable);
  } catch {
    return { ok: false, installed: null, pinned: pin.version, message: `${name} not found at ${pin.executable}.` };
  }
  try {
    const installed = await detect(pin.executable);
    const ok = sameVersion(installed, pin.version) && !!parseVersion(pin.version);
    return {
      ok,
      installed,
      pinned: pin.version,
      message: ok
        ? `${name} ${installed} matches the pin.`
        : `${name} ${installed} is installed but ${pin.version} is pinned. Builds are refused until they match.`,
    };
  } catch (err) {
    return { ok: false, installed: null, pinned: pin.version, message: `${name}: ${(err as Error).message}` };
  }
}

export function requirePin(check: VersionCheck): void {
  if (!check.ok) throw new JobError("RENDERER_VERSION_MISMATCH", check.message, { ...check });
}

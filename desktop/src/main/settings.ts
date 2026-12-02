import { promises as fs } from "node:fs";
import path from "node:path";
import os from "node:os";
import type { Settings } from "../shared/types";

/**
 * App settings, stored as JSON in the user-data folder. Holds no secrets: the
 * Supabase key is the publishable one, and the user's session lives in the
 * renderer's Supabase client. A service-role key is refused outright.
 */
export const PINNED_BLENDER_VERSION = "4.2.0";
export const PINNED_UE5_VERSION = "5.4.4";

export function defaultSettings(home = os.homedir()): Settings {
  const engineDir = path.join("D:", "Mac", "project", "WorldSmith", "propertyai", "floor_plan_reconstruction");
  return {
    websiteUrl: "http://127.0.0.1:3100",
    supabaseUrl: "",
    supabasePublishableKey: "",
    workerId: `desktop-${os.hostname()}`,
    engineDir,
    pythonExecutable: path.join(engineDir, "gpu_venv", "Scripts", "python.exe"),
    workDir: path.join(home, "CrestonAdmin", "work"),
    blender: {
      executable: "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe",
      version: PINNED_BLENDER_VERSION,
    },
    ue5: {
      executable: "C:\\Program Files\\Epic Games\\UE_5.4\\Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe",
      version: PINNED_UE5_VERSION,
      projectTemplate: path.join(engineDir, "..", "ue5", "CrestonTemplate", "CrestonTemplate.uproject"),
    },
    lightingPreset: "daylight",
    materialPack: "creston-pbr-v1",
    qualityTier: "standard",
    leaseSeconds: 900,
  };
}

/** Anything that looks like a secret key must never be stored by the app. */
export function looksLikeSecretKey(value: string): boolean {
  const v = value.trim();
  if (v.startsWith("sb_secret_")) return true;
  // Legacy JWT keys: refuse the service_role one.
  const parts = v.split(".");
  if (parts.length === 3) {
    try {
      const payload = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8")) as { role?: string };
      return payload.role === "service_role";
    } catch {
      return false;
    }
  }
  return false;
}

export function validateSettings(s: Settings): string[] {
  const problems: string[] = [];
  if (looksLikeSecretKey(s.supabasePublishableKey)) {
    problems.push("That is a service-role/secret key. The desktop app only accepts the publishable key.");
  }
  if (s.supabaseUrl && !/^https:\/\/[a-z0-9-]+\.supabase\.co\/?$/.test(s.supabaseUrl) && !/^http:\/\/(127\.0\.0\.1|localhost):\d+\/?$/.test(s.supabaseUrl)) {
    problems.push("Supabase URL must be https://<project>.supabase.co (or a local http://127.0.0.1:<port>).");
  }
  if (!/^https?:\/\//.test(s.websiteUrl)) problems.push("Website URL must start with http:// or https://.");
  if (!/^[A-Za-z0-9._-]{3,64}$/.test(s.workerId)) problems.push("Worker id must be 3-64 letters, digits, dot, dash or underscore.");
  if (!/^\d+\.\d+\.\d+$/.test(s.blender.version)) problems.push("Pin Blender to an exact version like 4.2.0.");
  if (!/^\d+\.\d+\.\d+$/.test(s.ue5.version)) problems.push("Pin UE5 to an exact version like 5.4.4.");
  if (s.ue5.streamUrl && !/^https:\/\//.test(s.ue5.streamUrl)) problems.push("The Pixel Streaming URL must start with https://.");
  if (s.leaseSeconds < 120 || s.leaseSeconds > 3600) problems.push("Lease must be between 120 and 3600 seconds.");
  return problems;
}

export class SettingsStore {
  constructor(private readonly file: string) {}

  async load(): Promise<Settings> {
    try {
      const raw = JSON.parse(await fs.readFile(this.file, "utf8")) as Partial<Settings>;
      const base = defaultSettings();
      return { ...base, ...raw, blender: { ...base.blender, ...raw.blender }, ue5: { ...base.ue5, ...raw.ue5 } };
    } catch {
      return defaultSettings();
    }
  }

  async save(next: Settings): Promise<string[]> {
    const problems = validateSettings(next);
    if (problems.length) return problems;
    await fs.mkdir(path.dirname(this.file), { recursive: true });
    const tmp = `${this.file}.tmp`;
    await fs.writeFile(tmp, JSON.stringify(next, null, 2), "utf8");
    await fs.rename(tmp, this.file);
    return [];
  }
}

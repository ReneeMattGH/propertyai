import type { QualityResult, SceneVersion } from "../shared/types";

/** Publish is enabled only once validation is visible; a failed gate needs a reason. */
export const MIN_OVERRIDE_REASON = 10;

export function publishState(scene: SceneVersion, reason: string): { enabled: boolean; needsOverride: boolean; hint: string } {
  if (scene.status !== "candidate") return { enabled: false, needsOverride: false, hint: `This version is ${scene.status}.` };
  const quality = scene.quality as QualityResult;
  if (!quality || !Array.isArray(quality.checks)) {
    return { enabled: false, needsOverride: false, hint: "No quality report on this version; rebuild it." };
  }
  if (quality.passed) return { enabled: true, needsOverride: false, hint: "All mandatory checks pass." };
  const ok = reason.trim().length >= MIN_OVERRIDE_REASON;
  return {
    enabled: ok,
    needsOverride: true,
    hint: ok
      ? "Publishing over a failed gate; your reason is stored on the scene version."
      : `Failed: ${quality.failed_checks.join(", ")}. Write a reason (${MIN_OVERRIDE_REASON}+ characters) to override.`,
  };
}

import { describe, expect, it } from "vitest";
import { publishState } from "../src/renderer/quality";
import type { SceneVersion } from "../src/shared/types";

const scene = (passed: boolean, status: SceneVersion["status"] = "candidate"): SceneVersion => ({
  id: "s", project_id: "p", version: 1, renderer: "threejs", status, glb_path: "x", thumbnail_path: null,
  validation_report: {}, quality: { passed, checks: [], failed_checks: passed ? [] : ["bake_present"] },
  quality_override: null, created_at: "", published_at: null,
});

describe("publish button", () => {
  it("is enabled for a passing candidate", () => expect(publishState(scene(true), "").enabled).toBe(true));
  it("needs a 10+ character reason over a failed gate", () => {
    expect(publishState(scene(false), "ok").enabled).toBe(false);
    expect(publishState(scene(false), "client accepted lightmaps").enabled).toBe(true);
  });
  it("is disabled for anything but a candidate", () => expect(publishState(scene(true, "ready"), "").enabled).toBe(false));
});

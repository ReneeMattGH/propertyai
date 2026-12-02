import { mkdtempSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import type { AdminApi } from "../src/main/api";
import { BuildRunner, stageForEngineProgress } from "../src/main/buildRunner";
import { ContractValidator } from "../src/main/contracts";
import type { Sidecar } from "../src/main/sidecar";
import type { UploadQueue } from "../src/main/uploadQueue";
import { defaultSettings } from "../src/main/settings";
import { JobError } from "../src/shared/errors";
import type { BuildJob } from "../src/shared/types";

const repo = path.resolve(__dirname, "..", "..");
const examples = path.join(repo, "contracts", "examples", "villa");

const job: BuildJob = {
  id: "11111111-1111-4111-8111-111111111111",
  project_id: "22222222-2222-4222-8222-222222222222",
  org_id: "33333333-3333-4333-8333-333333333333",
  drawing_version: 1,
  renderer: "threejs",
  status: "claimed",
  progress: 0,
  attempts: 1,
  max_attempts: 3,
  locked_by: "w",
  locked_at: null,
  lease_expires_at: null,
  error_code: null,
  error_detail: null,
  approved_settings: { approvedWidthMeters: 12, approvedLengthMeters: 9 },
  scene_version_id: null,
  created_at: "",
  updated_at: "",
};

function harness(opts: { blenderPasses?: boolean; sidecarError?: JobError; renderer?: "threejs" | "ue5"; withUe5?: boolean } = {}) {
  const work = mkdtempSync(path.join(os.tmpdir(), "br-"));
  const engineOut = path.join(work, "engine-out");
  const calls: string[] = [];
  const stages: string[] = [];
  const api = {
    claimNext: async (renderer: string) => (calls.push(`claim:${renderer}`), { ...job, renderer: opts.renderer ?? "threejs" }),
    mirror: async () => calls.push("mirror"),
    advance: async (_id: string, status: string, progress: number) => (stages.push(status), { status, progress }),
    sources: async () => ({ payload: { files: [{ name: "plan.png", signedUrl: "https://signed/plan" }], project: {} } }),
    download: async () => new Uint8Array([1, 2, 3]),
    fail: async (_id: string, code: string) => (calls.push(`fail:${code}`), {}),
  } as unknown as AdminApi;
  const sidecarCalls: Array<[string, Record<string, unknown>]> = [];
  const sidecar = {
    request: async (method: string, params: Record<string, unknown>, onProgress?: (p: unknown) => void) => {
      sidecarCalls.push([method, params]);
      if (method === "build_scene") {
        if (opts.sidecarError) throw opts.sidecarError;
        onProgress?.({ stage: "PARSING", label: "Parsing", progress: 10, message: "" });
        require("node:fs").mkdirSync(engineOut, { recursive: true });
        writeFileSync(path.join(engineOut, "scene.glb"), "glb");
        return {
          output_dir: engineOut,
          assets: {
            "scene.glb": path.join(engineOut, "scene.glb"),
            "scene_spec.json": path.join(examples, "scene_spec.json"),
            "plan.json": path.join(examples, "plan.json"),
          },
          validation_report: { geometry_valid: true },
        };
      }
      return { passed: false, checks: [], failed_checks: ["bake_present"] };
    },
  } as unknown as Sidecar;
  const enqueued: unknown[] = [];
  const ue5Inputs: Array<Record<string, unknown>> = [];
  const viewerChecked: boolean[] = [];
  const uploads = { enqueue: async (t: unknown) => enqueued.push(t), drain: async () => [] } as unknown as UploadQueue;
  const runner = new BuildRunner({
    api,
    sidecar,
    contracts: new ContractValidator(path.join(repo, "contracts", "v1")),
    uploads,
    settings: () => ({ ...defaultSettings(work), workDir: work }),
    blenderScriptsDir: path.join(repo, "blender"),
    runBlender: async (input) => {
      writeFileSync(path.join(input.outDir, "scene.glb"), "baked");
      writeFileSync(path.join(input.outDir, "validation.json"), "{}");
      return { passed: opts.blenderPasses ?? true, outputs: {}, validation: { checks: {} }, blenderVersion: "4.2.0" };
    },
    optimize: async () => {
      const stats = { bytes: 1, triangles: 1, primitives: 1, meshes: 1, materials: 1, textures: [], textureMemoryBytes: 0, extensionsUsed: [], lightmapPages: 1, ktx2: false };
      return { before: stats, after: stats };
    },
    viewerCheck: async () => {
      viewerChecked.push(true);
      return { ok: true, gpu: "test", softwareRenderer: false, fps: 60, frameMsP95: 17, maxDrawCalls: 10, maxTriangles: 10, textureMemoryBytes: 0, loadMs: 1, lightmaps: 1, views: [], sheetTile: [480, 270, 3] };
    },
    ue5ScriptsDir: path.join(repo, "ue5"),
    runUe5: opts.withUe5
      ? async (input) => {
          ue5Inputs.push(input);
          require("node:fs").mkdirSync(input.outDir, { recursive: true });
          const zip = path.join(input.outDir, "ue5_build.zip");
          writeFileSync(zip, "zip");
          return { outputs: { "ue5_build.zip": zip }, version: "5.4.4", level: "/Game/Creston/Scenes/x/L_x", manifest: { counts: { cameras: 7 } } };
        }
      : undefined,
    log: () => undefined,
  });
  return { runner, calls, stages, enqueued, sidecarCalls, viewerChecked, ue5Inputs };
}

describe("build runner", () => {
  it("maps engine progress to job stages", () => {
    expect(stageForEngineProgress(5)).toBe("parsing");
    expect(stageForEngineProgress(50)).toBe("reconstructing");
    expect(stageForEngineProgress(90)).toBe("furnishing");
  });

  it("claims, builds, gates and queues an immutable upload", async () => {
    const h = harness();
    const outcome = await h.runner.buildNext();
    expect(outcome?.jobId).toBe(job.id);
    expect(h.stages).toEqual(expect.arrayContaining(["parsing", "optimizing", "validating", "uploading"]));
    expect(h.stages.indexOf("optimizing")).toBeLessThan(h.stages.indexOf("validating"));
    const task = h.enqueued[0] as { files: Record<string, string>; quality: { passed: boolean }; validationReport: { passed: boolean } };
    expect(Object.keys(task.files).sort()).toEqual(["plan.json", "scene.glb", "scene_spec.json", "validation.json"]);
    expect(task.validationReport.passed).toBe(true);
    expect(task.quality.passed).toBe(false); // candidate still recorded; publish needs an override
    expect(h.sidecarCalls[0][1]).toMatchObject({ known_width: 12, known_length: 9 });
    expect(h.viewerChecked).toEqual([true]);
    const gate = h.sidecarCalls.find(([m]) => m === "quality_gate")!;
    expect(gate[1]).toMatchObject({ viewer_metrics: { fps: 60 } });
  });

  it("reports a structured failure and never uploads", async () => {
    const h = harness({ sidecarError: new JobError("GEOMETRY_INVALID", "furniture blocks a route") });
    await expect(h.runner.buildNext()).rejects.toMatchObject({ code: "GEOMETRY_INVALID" });
    expect(h.calls).toContain("fail:GEOMETRY_INVALID");
    expect(h.enqueued).toEqual([]);
  });

  it("fails with VALIDATION_MISMATCH when Blender's scene does not match the plan", async () => {
    const h = harness({ blenderPasses: false });
    await expect(h.runner.buildNext()).rejects.toMatchObject({ code: "VALIDATION_MISMATCH" });
    expect(h.calls).toContain("fail:VALIDATION_MISMATCH");
  });

  it("premium jobs build the same scene_spec in external UE5 and upload a ue5 scene version", async () => {
    const h = harness({ renderer: "ue5", withUe5: true });
    const outcome = await h.runner.buildNext("ue5");
    expect(h.calls).toContain("claim:ue5");
    const input = h.ue5Inputs[0];
    expect(input.sceneSpecPath).toBe(path.join(examples, "scene_spec.json"));
    expect(String(input.glbPath)).toMatch(/blender[\\/]scene\.glb$/);
    expect(input.delivery).toBe("packaged");
    // No Three.js viewer pass or GLB quality gate for the UE5 scene.
    expect(h.viewerChecked).toEqual([]);
    const task = h.enqueued[0] as { files: Record<string, string>; ue5Delivery: string; validationReport: { renderer: string; passed: boolean } };
    expect(Object.keys(task.files).sort()).toEqual(["scene_spec.json", "ue5_build.zip", "validation.json"]);
    expect(task.ue5Delivery).toBe("packaged");
    expect(task.validationReport).toMatchObject({ renderer: "ue5", passed: true });
    expect(outcome?.outDir).toMatch(/ue5$/);
  });

  it("refuses a premium build when UE5 is not configured, before claiming", async () => {
    const h = harness({ renderer: "ue5" });
    await expect(h.runner.buildNext("ue5")).rejects.toMatchObject({ code: "RENDERER_FAILED" });
    expect(h.calls).not.toContain("claim:ue5");
  });
});

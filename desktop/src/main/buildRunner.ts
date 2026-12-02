import { randomUUID } from "node:crypto";
import { promises as fs } from "node:fs";
import path from "node:path";
import { asJobError, JobError } from "../shared/errors";
import type { BuildJob, JobStage, QualityResult, Settings } from "../shared/types";
import { JOB_STAGES } from "../shared/types";
import type { AdminApi } from "./api";
import type { BlenderBuildInput, BlenderBuildResult } from "./blender";
import type { GlbStats } from "./optimizeGlb";
import type { ViewerMetrics } from "./viewerHarness";
import type { ContractValidator } from "./contracts";
import type { Sidecar } from "./sidecar";
import type { UploadQueue } from "./uploadQueue";
import type { Ue5BuildInput, Ue5BuildResult, Ue5Delivery } from "./ue5";

/**
 * One build, end to end, on this machine:
 *   claim -> download sources -> engine (sidecar) -> scene_spec check ->
 *   Blender -> quality gate -> queue upload -> complete_build_job -> mirror.
 * Each stage moves the job forward with advance_build_job (which also renews
 * the lease). Any failure is reported with fail_build_job and a structured
 * code; retryable codes go back to the queue server-side (max 3 attempts).
 */
export interface RunnerDeps {
  api: AdminApi;
  sidecar: Sidecar;
  contracts: ContractValidator;
  uploads: UploadQueue;
  settings: () => Settings;
  blenderScriptsDir: string;
  runBlender: (input: BlenderBuildInput) => Promise<BlenderBuildResult>;
  /** Meshopt-compresses the GLB in place (keeps scene.unoptimised.glb next to it). */
  optimize: (glb: string) => Promise<{ before: GlbStats; after: GlbStats }>;
  /** Renders the final GLB in the reference viewer: thumbnail, regression views, metrics. */
  viewerCheck: (glb: string, outDir: string) => Promise<ViewerMetrics>;
  /** UE5 premium path (optional): external, pinned UnrealEditor-Cmd. */
  ue5ScriptsDir?: string;
  runUe5?: (input: Ue5BuildInput) => Promise<Ue5BuildResult>;
  ue5Delivery?: () => { delivery: Ue5Delivery; streamUrl: string | null };
  log: (jobId: string | null, message: string, level?: "info" | "warn" | "error") => void;
  onJob?: (job: Partial<BuildJob> & { id: string }) => void;
}

/** Engine progress (0-100 across parse/reconstruct/furnish) -> job stage. */
export function stageForEngineProgress(pct: number): JobStage {
  if (pct < 35) return "parsing";
  if (pct < 65) return "reconstructing";
  return "furnishing";
}

export function rank(stage: JobStage): number {
  return (JOB_STAGES as readonly string[]).indexOf(stage);
}

export interface BuildOutcome {
  jobId: string;
  projectId: string;
  sceneVersionId: string;
  quality: QualityResult;
  outDir: string;
}

const SAFE = /[^a-zA-Z0-9._-]/g;

export class BuildRunner {
  private current: AbortController | null = null;

  constructor(private readonly deps: RunnerDeps) {}

  get busy(): boolean {
    return !!this.current;
  }

  cancel(): void {
    this.current?.abort();
  }

  /**
   * Claims and builds the next approved job. Returns null when the queue is
   * empty. Standard (threejs) and premium (ue5) jobs are separate queues, so
   * a premium build never holds up a standard one.
   */
  async buildNext(renderer: "threejs" | "ue5" = "threejs"): Promise<BuildOutcome | null> {
    if (this.current) throw new Error("A build is already running.");
    if (renderer === "ue5" && !this.deps.runUe5) throw new JobError("RENDERER_FAILED", "UE5 is not configured on this machine.");
    const job = await this.deps.api.claimNext(renderer);
    if (!job) return null;
    this.current = new AbortController();
    try {
      return await this.build(job, this.current.signal);
    } finally {
      this.current = null;
    }
  }

  async build(job: BuildJob, signal: AbortSignal): Promise<BuildOutcome> {
    const { api, log } = this.deps;
    const s = this.deps.settings();
    let stage: JobStage = "claimed";
    let lastSent = 0;
    const advance = async (next: JobStage, pct: number, message: string, force = false) => {
      if (signal.aborted) throw new JobError("INTERNAL", "Build cancelled by the operator.");
      const moved = rank(next) > rank(stage);
      if (!moved && !force && Date.now() - lastSent < 5_000) return;
      if (moved) stage = next;
      lastSent = Date.now();
      const row = await api.advance(job.id, stage, pct, message);
      this.deps.onJob?.({ id: job.id, status: row.status, progress: row.progress });
      if (moved) await api.mirror(job.id).catch(() => undefined);
    };

    log(job.id, `Claimed job ${job.id} for project ${job.project_id} (attempt ${job.attempts}).`);
    await api.mirror(job.id).catch(() => undefined);
    const root = path.join(s.workDir, job.project_id, job.id);
    const inputs = path.join(root, "inputs");
    const engineWork = path.join(root, "engine");
    const blenderOut = path.join(root, "blender");
    try {
      await fs.mkdir(inputs, { recursive: true });
      await fs.mkdir(blenderOut, { recursive: true });

      // 1. sources
      await advance("parsing", 5, "Downloading approved drawings", true);
      const { payload } = await api.sources(job.id);
      const docs: string[] = [];
      for (const [i, file] of (payload.files ?? []).entries()) {
        if (!file.signedUrl) continue;
        const target = path.join(inputs, `${String(i).padStart(2, "0")}_${path.basename(file.name || "drawing").replace(SAFE, "_")}`);
        await fs.writeFile(target, await api.download(file.signedUrl));
        docs.push(target);
      }
      if (!docs.length) throw new JobError("SOURCE_MISSING", "No source drawings could be downloaded.");
      log(job.id, `Downloaded ${docs.length} drawing(s).`);

      // 2. engine
      const ops = (job.approved_settings ?? {}) as Record<string, unknown>;
      const project = (payload.project ?? {}) as Record<string, unknown>;
      const num = (v: unknown) => (v == null || v === "" ? null : Number(v));
      const engine = await this.deps.sidecar.request<{
        output_dir: string;
        assets: Record<string, string>;
        validation_report: Record<string, unknown>;
      }>(
        "build_scene",
        {
          project_id: job.project_id,
          run_id: job.id,
          document_paths: docs,
          work_dir: engineWork,
          known_width: num(ops.approvedWidthMeters ?? project.planWidthMeters),
          known_length: num(ops.approvedLengthMeters ?? project.planLengthMeters),
          style: String(ops.approvedFurnishingStyle ?? project.furnishingStyle ?? "modern"),
          num_floors: Number(ops.approvedNumFloors ?? project.floors ?? 1) || 1,
          lighting_preset: s.lightingPreset,
          material_pack: s.materialPack,
          quality_tier: s.qualityTier,
        },
        (p) => {
          log(job.id, `[engine] ${p.label || p.stage}: ${p.message}`);
          void advance(stageForEngineProgress(p.progress), Math.min(70, p.progress * 0.7), p.label || p.stage).catch((err) =>
            log(job.id, `progress update failed: ${(err as Error).message}`, "warn"),
          );
        },
      );
      const specPath = engine.assets["scene_spec.json"];
      if (!specPath) throw new JobError("CONTRACT_INVALID", "Engine produced no scene_spec.json.");
      const spec = await this.deps.contracts.requireFile("scene_spec", specPath);
      if (engine.assets["plan.json"]) await this.deps.contracts.requireFile("plan", engine.assets["plan.json"]);

      // 3. Blender
      await advance("optimizing", 72, `Blender ${s.blender.version}: materials, bake, GLB`, true);
      const previous = await this.previousOutput(job.project_id);
      const blender = await this.deps.runBlender({
        pin: s.blender,
        scriptsDir: this.deps.blenderScriptsDir,
        sceneSpecPath: specPath,
        engineGlbPath: engine.assets["scene.glb"],
        outDir: blenderOut,
        lightingPreset: s.lightingPreset,
        materialPack: s.materialPack,
        qualityTier: s.qualityTier,
        previousDir: previous,
        onLine: (line) => {
          if (line.startsWith("[creston]")) log(job.id, `[blender] ${line.slice(9).trim()}`);
        },
        signal,
      });
      if (!blender.passed) throw new JobError("VALIDATION_MISMATCH", "Blender scene does not match the plan.", blender.validation);
      if (job.renderer === "ue5") {
        return await this.premium(job, { specPath, spec, engine, blender, blenderOut, root, advance, signal });
      }

      // 4. optimise, render in the reference viewer, quality gate
      const glbPath = blender.outputs["scene.glb"] ?? path.join(blenderOut, "scene.glb");
      const optimised = await this.deps.optimize(glbPath);
      log(job.id, `GLB ${(optimised.before.bytes / 1e6).toFixed(1)} MB -> ${(optimised.after.bytes / 1e6).toFixed(1)} MB, ${optimised.after.triangles} triangles.`);
      await advance("validating", 86, "Rendering in the reference viewer", true);
      let viewerMetrics: ViewerMetrics | null = null;
      try {
        viewerMetrics = await this.deps.viewerCheck(glbPath, blenderOut);
        log(job.id, `Viewer: ${viewerMetrics.fps ?? "?"} FPS on ${viewerMetrics.gpu}, ${viewerMetrics.maxDrawCalls} draw calls max.`);
      } catch (err) {
        // The gate records the missing metrics as a failed check; the build still completes as a candidate.
        log(job.id, `Viewer check failed: ${(err as Error).message}`, "warn");
      }
      await advance("validating", 88, "Quality gate", true);
      const quality = await this.deps.sidecar.request<QualityResult>("quality_gate", {
        output_dir: blenderOut,
        previous_dir: previous,
        viewer_metrics: viewerMetrics,
      });
      quality.lighting_preset = s.lightingPreset;
      quality.material_pack = s.materialPack;
      quality.quality_tier = s.qualityTier;
      log(job.id, quality.passed ? "Quality gate passed." : `Quality gate failed: ${quality.failed_checks.join(", ")}`, quality.passed ? "info" : "warn");

      // 5. upload (queued, survives restarts and network loss)
      await advance("uploading", 90, "Queueing upload", true);
      const files: Record<string, string> = {};
      for (const name of ["scene.glb", "thumbnail.webp", "validation.json", "regression.png"]) {
        const p = blender.outputs[name] ?? path.join(blenderOut, name);
        if (await exists(p)) files[name] = p;
      }
      for (const name of ["scene_spec.json", "plan.json", "collision.json"]) {
        if (engine.assets[name]) files[name] = engine.assets[name];
      }
      if (!files["scene.glb"]) throw new JobError("RENDERER_FAILED", "Blender wrote no scene.glb.");
      const sceneVersionId = randomUUID();
      const validationReport = {
        ...engine.validation_report,
        passed: engine.validation_report.geometry_valid === true && blender.passed,
        blender: { version: blender.blenderVersion, ...blender.validation },
        quality,
      };
      await this.deps.uploads.enqueue({
        jobId: job.id,
        projectId: job.project_id,
        sceneVersionId,
        files,
        validationReport,
        quality: quality as unknown as Record<string, unknown>,
        sceneSpecVersion: String((spec as { schema_version?: string }).schema_version ?? "") || null,
      });
      await this.deps.uploads.drain();
      await this.rememberOutput(job.project_id, blenderOut);
      return { jobId: job.id, projectId: job.project_id, sceneVersionId, quality, outDir: blenderOut };
    } catch (err) {
      const jobErr = asJobError(err);
      log(job.id, `Build failed: ${jobErr.code}: ${jobErr.message}`, "error");
      try {
        await api.fail(job.id, jobErr.code, { message: jobErr.message, stage, ...jobErr.detail });
        await api.mirror(job.id);
      } catch (reportErr) {
        log(job.id, `Could not report the failure: ${(reportErr as Error).message}`, "warn");
      }
      throw jobErr;
    }
  }

  /**
   * UE5 premium build from the same scene_spec and the same Blender-built GLB
   * (geometry, materials, furniture), in the pinned external editor. Uploads
   * the packaged build or stream descriptor as its own scene_version with
   * renderer ue5; the web scene is untouched.
   */
  private async premium(
    job: BuildJob,
    ctx: {
      specPath: string;
      spec: unknown;
      engine: { assets: Record<string, string>; validation_report: Record<string, unknown> };
      blender: BlenderBuildResult;
      blenderOut: string;
      root: string;
      advance: (next: JobStage, pct: number, message: string, force?: boolean) => Promise<void>;
      signal: AbortSignal;
    },
  ): Promise<BuildOutcome> {
    const { log } = this.deps;
    const s = this.deps.settings();
    const runUe5 = this.deps.runUe5;
    if (!runUe5) throw new JobError("RENDERER_FAILED", "UE5 is not configured on this machine.");
    const { delivery, streamUrl } = this.deps.ue5Delivery?.() ?? { delivery: "packaged" as const, streamUrl: null };
    const ueOut = path.join(ctx.root, "ue5");
    await ctx.advance("optimizing", 80, `Unreal ${s.ue5.version}: importing the scene (${delivery})`, true);
    const ue = await runUe5({
      pin: s.ue5,
      scriptsDir: this.deps.ue5ScriptsDir ?? path.join(this.deps.blenderScriptsDir, "..", "ue5"),
      sceneSpecPath: ctx.specPath,
      glbPath: ctx.blender.outputs["scene.glb"] ?? path.join(ctx.blenderOut, "scene.glb"),
      validationPath: ctx.blender.outputs["validation.json"] ?? path.join(ctx.blenderOut, "validation.json"),
      outDir: ueOut,
      delivery,
      streamUrl,
      onLine: (line) => {
        if (line.includes("[creston]")) log(job.id, `[ue5] ${line.slice(line.indexOf("[creston]") + 9).trim()}`);
      },
      signal: ctx.signal,
    });
    log(job.id, `Unreal ${ue.version} built ${ue.level}.`);

    await ctx.advance("validating", 88, "Checking the UE5 outputs", true);
    const artifact = delivery === "packaged" ? "ue5_build.zip" : "ue5_stream.json";
    if (!ue.outputs[artifact]) throw new JobError("RENDERER_FAILED", `UE5 wrote no ${artifact}.`);
    // The premium scene is geometry-identical to the Blender scene, whose plan
    // conformance already passed; UE5 checks its own import bounds against the plan.
    const validationReport = {
      ...ctx.engine.validation_report,
      passed: ctx.engine.validation_report.geometry_valid === true && ctx.blender.passed,
      renderer: "ue5",
      blender: { version: ctx.blender.blenderVersion, ...ctx.blender.validation },
      ue5: { version: ue.version, level: ue.level, delivery, manifest: ue.manifest },
    };
    const validationPath = path.join(ueOut, "validation.json");
    await fs.writeFile(validationPath, JSON.stringify(validationReport, null, 2));
    const files: Record<string, string> = { [artifact]: ue.outputs[artifact], "validation.json": validationPath };
    const preview = path.join(ctx.blenderOut, "preview_cycles.webp");
    const thumb = (await exists(path.join(ctx.blenderOut, "thumbnail.webp"))) ? path.join(ctx.blenderOut, "thumbnail.webp") : preview;
    if (await exists(thumb)) files["thumbnail.webp"] = thumb;
    files["scene_spec.json"] = ctx.specPath;

    await ctx.advance("uploading", 90, "Queueing upload", true);
    const sceneVersionId = randomUUID();
    const quality = { passed: validationReport.passed, checks: [], failed_checks: validationReport.passed ? [] : ["plan_conformance"],
      renderer: "ue5", lighting_preset: s.lightingPreset, material_pack: s.materialPack, quality_tier: "premium" } as unknown as QualityResult;
    await this.deps.uploads.enqueue({
      jobId: job.id,
      projectId: job.project_id,
      sceneVersionId,
      files,
      validationReport,
      quality: quality as unknown as Record<string, unknown>,
      sceneSpecVersion: String((ctx.spec as { schema_version?: string }).schema_version ?? "") || null,
      ue5Delivery: delivery,
    });
    await this.deps.uploads.drain();
    return { jobId: job.id, projectId: job.project_id, sceneVersionId, quality, outDir: ueOut };
  }

  private memoFile(): string {
    return path.join(this.deps.settings().workDir, "last-outputs.json");
  }

  private async previousOutput(projectId: string): Promise<string | null> {
    try {
      const memo = JSON.parse(await fs.readFile(this.memoFile(), "utf8")) as Record<string, string>;
      return memo[projectId] && (await exists(memo[projectId])) ? memo[projectId] : null;
    } catch {
      return null;
    }
  }

  private async rememberOutput(projectId: string, dir: string): Promise<void> {
    let memo: Record<string, string> = {};
    try {
      memo = JSON.parse(await fs.readFile(this.memoFile(), "utf8"));
    } catch {
      /* first build */
    }
    memo[projectId] = dir;
    await fs.writeFile(this.memoFile(), JSON.stringify(memo, null, 2));
  }
}

async function exists(p: string | undefined): Promise<boolean> {
  if (!p) return false;
  try {
    await fs.access(p);
    return true;
  } catch {
    return false;
  }
}

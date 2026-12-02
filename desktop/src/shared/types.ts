export type Renderer = "threejs" | "ue5";
export type LightingPreset = "daylight" | "overcast" | "dusk" | "evening";
export type QualityTier = "draft" | "standard" | "premium";

export const JOB_STAGES = [
  "queued",
  "claimed",
  "parsing",
  "reconstructing",
  "furnishing",
  "optimizing",
  "validating",
  "uploading",
  "ready",
] as const;
export type JobStage = (typeof JOB_STAGES)[number] | "failed" | "cancelled";

export interface BuildJob {
  id: string;
  project_id: string;
  org_id: string;
  drawing_version: number;
  renderer: Renderer;
  status: JobStage;
  progress: number;
  attempts: number;
  max_attempts: number;
  locked_by: string | null;
  locked_at: string | null;
  lease_expires_at: string | null;
  error_code: string | null;
  error_detail: Record<string, unknown> | null;
  approved_settings: Record<string, unknown>;
  scene_version_id: string | null;
  created_at: string;
  updated_at: string;
  project?: { id: string; name: string; status: string } | null;
}

export interface SceneVersion {
  id: string;
  project_id: string;
  version: number;
  renderer: Renderer;
  status: "candidate" | "ready" | "rejected" | "superseded";
  glb_path: string | null;
  thumbnail_path: string | null;
  validation_report: Record<string, unknown>;
  quality: QualityResult | Record<string, never>;
  quality_override: Record<string, unknown> | null;
  created_at: string;
  published_at: string | null;
}

export interface QualityCheck {
  id: string;
  label: string;
  passed: boolean;
  mandatory: boolean;
  value?: unknown;
  threshold?: unknown;
  reason?: string;
  automated: "full" | "approximate" | "manual";
}

export interface QualityResult {
  passed: boolean;
  checks: QualityCheck[];
  failed_checks: string[];
  lighting_preset?: LightingPreset;
  material_pack?: string;
  quality_tier?: QualityTier;
}

export interface RendererPin {
  executable: string;
  version: string; // exact, e.g. "4.2.0" or "5.4.4"
}

export interface Settings {
  websiteUrl: string;
  supabaseUrl: string;
  supabasePublishableKey: string;
  workerId: string;
  engineDir: string; // propertyai/floor_plan_reconstruction
  pythonExecutable: string; // e.g. engineDir\gpu_venv\Scripts\python.exe
  workDir: string;
  blender: RendererPin;
  ue5: RendererPin & {
    projectTemplate: string;
    /** Premium delivery: a packaged Windows build (default) or a Pixel Streaming link. */
    delivery?: "packaged" | "pixel_streaming";
    /** https URL of the Pixel Streaming player that serves this machine's builds. */
    streamUrl?: string | null;
  };
  lightingPreset: LightingPreset;
  materialPack: string;
  qualityTier: QualityTier;
  leaseSeconds: number;
}

export interface LogLine {
  at: string;
  jobId: string | null;
  level: "info" | "warn" | "error";
  message: string;
}

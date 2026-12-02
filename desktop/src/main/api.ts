import { JobError, type JobErrorCode, JOB_ERROR_CODES } from "../shared/errors";
import type { BuildJob, SceneVersion } from "../shared/types";

/**
 * Talks to Supabase (RPCs, with the signed-in staff member's JWT and the
 * publishable key) and to the website's /api/admin/jobs routes (which hold the
 * service role server-side and hand back short-lived signed URLs). The desktop
 * app never sees a service-role key.
 */
export interface ApiConfig {
  websiteUrl: string;
  supabaseUrl: string;
  supabasePublishableKey: string;
  workerId: string;
  leaseSeconds: number;
}

export type FetchFn = typeof fetch;

export class ApiError extends Error {
  constructor(message: string, public readonly status: number, public readonly code: JobErrorCode | null) {
    super(message);
  }
}

/** Postgres exceptions from the RPCs start with an error code ("LEASE_LOST: ..."). */
export function codeFromMessage(message: string): JobErrorCode | null {
  const m = /^([A-Z_]+):/.exec(message.trim());
  return m && m[1] in JOB_ERROR_CODES ? (m[1] as JobErrorCode) : null;
}

export class AdminApi {
  private token: string | null = null;

  constructor(private readonly cfg: () => ApiConfig, private readonly fetchFn: FetchFn = fetch) {}

  setAccessToken(token: string | null): void {
    this.token = token;
  }

  get signedIn(): boolean {
    return !!this.token;
  }

  private authHeaders(): Record<string, string> {
    if (!this.token) throw new JobError("INTERNAL", "Sign in first.");
    return { Authorization: `Bearer ${this.token}`, apikey: this.cfg().supabasePublishableKey };
  }

  private async call<T>(url: string, init: RequestInit): Promise<T> {
    let res: Response;
    try {
      res = await this.fetchFn(url, { ...init, signal: init.signal ?? AbortSignal.timeout(60_000) });
    } catch (err) {
      throw new ApiError(`Network error: ${(err as Error).message}`, 0, null);
    }
    const text = await res.text();
    let body: unknown = null;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
      body = text;
    }
    if (!res.ok) {
      const b = (body ?? {}) as { message?: string; errorCode?: string };
      const message = b.message ?? (typeof body === "string" ? body : res.statusText);
      const code = (b.errorCode && b.errorCode in JOB_ERROR_CODES ? (b.errorCode as JobErrorCode) : null) ?? codeFromMessage(message);
      throw new ApiError(message, res.status, code);
    }
    return body as T;
  }

  rpc<T>(name: string, args: Record<string, unknown>): Promise<T> {
    const base = this.cfg().supabaseUrl.replace(/\/$/, "");
    return this.call<T>(`${base}/rest/v1/rpc/${name}`, {
      method: "POST",
      headers: { ...this.authHeaders(), "Content-Type": "application/json" },
      body: JSON.stringify(args),
    });
  }

  private rest<T>(pathAndQuery: string): Promise<T> {
    const base = this.cfg().supabaseUrl.replace(/\/$/, "");
    return this.call<T>(`${base}/rest/v1/${pathAndQuery}`, { headers: this.authHeaders() });
  }

  private site<T>(path: string, body: unknown): Promise<T> {
    const base = this.cfg().websiteUrl.replace(/\/$/, "");
    return this.call<T>(`${base}${path}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${this.token ?? ""}`, "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  /** Role of the signed-in user; the app only works for staff roles. */
  async myRole(userId: string): Promise<string | null> {
    const rows = await this.rest<Array<{ role: string }>>(`profiles?select=role&id=eq.${encodeURIComponent(userId)}`);
    return rows[0]?.role ?? null;
  }

  listJobs(): Promise<BuildJob[]> {
    return this.rest<BuildJob[]>(
      "build_jobs?select=*,project:projects(id,name,status)&order=created_at.desc&limit=100",
    );
  }

  sceneVersions(projectId: string): Promise<SceneVersion[]> {
    return this.rest<SceneVersion[]>(
      `scene_versions?select=*&project_id=eq.${encodeURIComponent(projectId)}&order=version.desc&limit=20`,
    );
  }

  async claimNext(renderer: "threejs" | "ue5" | null = "threejs"): Promise<BuildJob | null> {
    const { workerId, leaseSeconds } = this.cfg();
    const rows = await this.rpc<BuildJob[]>("claim_next_build_job", {
      p_worker: workerId,
      p_lease_seconds: leaseSeconds,
      p_renderer: renderer,
    });
    return rows[0] ?? null;
  }

  advance(jobId: string, status: string, progress: number, message: string): Promise<BuildJob> {
    const { workerId, leaseSeconds } = this.cfg();
    return this.rpc<BuildJob>("advance_build_job", {
      p_job_id: jobId,
      p_worker: workerId,
      p_status: status,
      p_progress: Math.round(progress),
      p_message: message.slice(0, 500),
      p_lease_seconds: leaseSeconds,
    });
  }

  fail(jobId: string, code: JobErrorCode, detail: Record<string, unknown>): Promise<BuildJob> {
    return this.rpc<BuildJob>("fail_build_job", {
      p_job_id: jobId,
      p_worker: this.cfg().workerId,
      p_error_code: code,
      p_error_detail: detail,
    });
  }

  complete(args: {
    jobId: string;
    sceneVersionId: string;
    paths: Record<string, string>;
    validationReport: Record<string, unknown>;
    sceneSpecVersion: string | null;
    quality: Record<string, unknown>;
    ue5Delivery?: string | null;
  }): Promise<SceneVersion> {
    return this.rpc<SceneVersion>("complete_build_job", {
      p_job_id: args.jobId,
      p_worker: this.cfg().workerId,
      p_scene_version_id: args.sceneVersionId,
      p_glb_path: args.paths["scene.glb"] ?? null,
      p_thumbnail_path: args.paths["thumbnail.webp"] ?? null,
      p_validation_path: args.paths["validation.json"] ?? null,
      p_validation_report: args.validationReport,
      p_scene_spec_path: args.paths["scene_spec.json"] ?? null,
      p_scene_spec_version: args.sceneSpecVersion,
      p_quality: args.quality,
      p_ue5_artifact_path: args.paths["ue5_build.zip"] ?? args.paths["ue5_stream.json"] ?? null,
      p_ue5_delivery: args.ue5Delivery ?? null,
    });
  }

  sources(jobId: string): Promise<{ payload: { files?: Array<{ name: string; signedUrl: string }>; project?: Record<string, unknown> } }> {
    return this.site(`/api/admin/jobs/${jobId}/sources`, { workerId: this.cfg().workerId });
  }

  uploadUrls(jobId: string, sceneVersionId: string, files: string[]): Promise<{ uploads: Record<string, { signedUrl: string; path: string }> }> {
    return this.site(`/api/admin/jobs/${jobId}/upload-urls`, { workerId: this.cfg().workerId, sceneVersionId, files });
  }

  mirror(jobId: string): Promise<unknown> {
    return this.site(`/api/admin/jobs/${jobId}/mirror`, {});
  }

  publish(projectId: string, sceneVersionId: string, overrideReason: string | null): Promise<unknown> {
    return this.site(`/api/ops/projects/${projectId}/publish`, {
      action: "publish",
      sceneVersionId,
      overrideReason: overrideReason || undefined,
    });
  }

  async desktopVersionPolicy(): Promise<{ minimumVersion: string; latestVersion?: string; downloadUrl?: string }> {
    const base = this.cfg().websiteUrl.replace(/\/$/, "");
    return this.call(`${base}/api/admin/desktop-version`, { method: "GET" });
  }

  /** PUT a file to a Supabase signed upload URL (never upserts). */
  async putSigned(signedUrl: string, bytes: Uint8Array, contentType: string): Promise<"uploaded" | "exists"> {
    let res: Response;
    try {
      res = await this.fetchFn(signedUrl, {
        method: "PUT",
        headers: { "Content-Type": contentType, "x-upsert": "false" },
        body: bytes,
        signal: AbortSignal.timeout(10 * 60_000),
      });
    } catch (err) {
      throw new ApiError(`Network error: ${(err as Error).message}`, 0, "UPLOAD_FAILED");
    }
    if (res.ok) return "uploaded";
    const text = await res.text();
    // Storage answers 400/409 "Duplicate"/"already exists" when the object is there.
    if ((res.status === 409 || res.status === 400) && /duplicate|already exists/i.test(text)) return "exists";
    throw new ApiError(`Upload failed (${res.status}): ${text.slice(0, 200)}`, res.status, "UPLOAD_FAILED");
  }

  async download(url: string): Promise<Uint8Array> {
    const res = await this.fetchFn(url, { signal: AbortSignal.timeout(10 * 60_000) }).catch((err: Error) => {
      throw new JobError("SOURCE_DOWNLOAD_FAILED", `Download failed: ${err.message}`);
    });
    if (!res.ok) throw new JobError("SOURCE_DOWNLOAD_FAILED", `Download failed (${res.status}).`);
    return new Uint8Array(await res.arrayBuffer());
  }
}

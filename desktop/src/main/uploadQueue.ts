import { promises as fs } from "node:fs";
import path from "node:path";
import { ApiError, type AdminApi } from "./api";

/**
 * Persisted upload queue. A finished build is written here first, so closing
 * the app or losing the network never loses it. Each attempt asks the website
 * for fresh signed URLs (they are short-lived), uploads the files that are not
 * up yet, then records the scene version with complete_build_job. Retries back
 * off exponentially; a lost lease or a 4xx other than 408/429 is final.
 */
export interface UploadTask {
  jobId: string;
  projectId: string;
  sceneVersionId: string;
  files: Record<string, string>; // output name -> local path
  uploaded: Record<string, string>; // output name -> storage path
  validationReport: Record<string, unknown>;
  quality: Record<string, unknown>;
  sceneSpecVersion: string | null;
  /** Set for UE5 premium builds (packaged or pixel_streaming). */
  ue5Delivery?: string | null;
  attempts: number;
  nextAttemptAt: number;
  lastError: string | null;
  state: "pending" | "done" | "failed";
}

export const MAX_UPLOAD_ATTEMPTS = 8;

export function backoffMs(attempt: number): number {
  return Math.min(15 * 60_000, 5_000 * 2 ** Math.max(0, attempt - 1));
}

export function isFinal(err: unknown): boolean {
  if (err instanceof ApiError) {
    if (err.code === "LEASE_LOST" || err.code === "VALIDATION_MISMATCH") return true;
    if (err.status >= 400 && err.status < 500 && err.status !== 408 && err.status !== 429) return true;
  }
  return false;
}

const CONTENT_TYPES: Record<string, string> = {
  ".glb": "model/gltf-binary",
  ".json": "application/json",
  ".webp": "image/webp",
  ".png": "image/png",
  ".zip": "application/zip",
  ".mp4": "video/mp4",
};

export class UploadQueue {
  private tasks: UploadTask[] = [];
  private busy = false;

  constructor(
    private readonly file: string,
    private readonly api: AdminApi,
    private readonly log: (jobId: string, msg: string, level?: "info" | "warn" | "error") => void,
    private readonly now: () => number = Date.now,
  ) {}

  async load(): Promise<void> {
    try {
      this.tasks = JSON.parse(await fs.readFile(this.file, "utf8"));
    } catch {
      this.tasks = [];
    }
  }

  private async save(): Promise<void> {
    await fs.mkdir(path.dirname(this.file), { recursive: true });
    await fs.writeFile(`${this.file}.tmp`, JSON.stringify(this.tasks, null, 2));
    await fs.rename(`${this.file}.tmp`, this.file);
  }

  list(): UploadTask[] {
    return this.tasks.map((t) => ({ ...t }));
  }

  async enqueue(task: Omit<UploadTask, "uploaded" | "attempts" | "nextAttemptAt" | "lastError" | "state">): Promise<void> {
    this.tasks.push({ ...task, uploaded: {}, attempts: 0, nextAttemptAt: 0, lastError: null, state: "pending" });
    await this.save();
  }

  /** Runs every due task once. Returns the tasks that finished on this pass. */
  async drain(): Promise<UploadTask[]> {
    if (this.busy) return [];
    this.busy = true;
    const finished: UploadTask[] = [];
    try {
      for (const task of this.tasks.filter((t) => t.state === "pending" && t.nextAttemptAt <= this.now())) {
        task.attempts += 1;
        try {
          await this.runOnce(task);
          task.state = "done";
          task.lastError = null;
          finished.push(task);
          this.log(task.jobId, `Uploaded scene version ${task.sceneVersionId}.`);
        } catch (err) {
          task.lastError = (err as Error).message;
          if (isFinal(err) || task.attempts >= MAX_UPLOAD_ATTEMPTS) {
            task.state = "failed";
            this.log(task.jobId, `Upload stopped: ${task.lastError}`, "error");
            try {
              await this.api.fail(task.jobId, "UPLOAD_FAILED", { message: task.lastError, attempts: task.attempts });
              await this.api.mirror(task.jobId);
            } catch {
              /* lease may be gone; the job times out server-side */
            }
          } else {
            task.nextAttemptAt = this.now() + backoffMs(task.attempts);
            this.log(task.jobId, `Upload attempt ${task.attempts} failed, retrying: ${task.lastError}`, "warn");
          }
        }
        await this.save();
      }
      this.tasks = this.tasks.filter((t) => t.state === "pending" || t.state === "failed");
      await this.save();
    } finally {
      this.busy = false;
    }
    return finished;
  }

  private async runOnce(task: UploadTask): Promise<void> {
    // Keeps the lease alive while the upload is retried.
    await this.api.advance(task.jobId, "uploading", 92, `Uploading (attempt ${task.attempts})`);
    const remaining = Object.keys(task.files).filter((f) => !task.uploaded[f]);
    if (remaining.length) {
      const { uploads } = await this.api.uploadUrls(task.jobId, task.sceneVersionId, remaining);
      for (const name of remaining) {
        const target = uploads[name];
        if (!target) throw new ApiError(`No upload URL for ${name}.`, 502, "UPLOAD_FAILED");
        const bytes = new Uint8Array(await fs.readFile(task.files[name]));
        const type = CONTENT_TYPES[path.extname(name).toLowerCase()] ?? "application/octet-stream";
        await this.api.putSigned(target.signedUrl, bytes, type);
        task.uploaded[name] = target.path;
        await this.save();
      }
    }
    await this.api.complete({
      jobId: task.jobId,
      sceneVersionId: task.sceneVersionId,
      paths: task.uploaded,
      validationReport: task.validationReport,
      sceneSpecVersion: task.sceneSpecVersion,
      quality: task.quality,
      ue5Delivery: task.ue5Delivery ?? null,
    });
    await this.api.mirror(task.jobId).catch(() => undefined);
  }
}

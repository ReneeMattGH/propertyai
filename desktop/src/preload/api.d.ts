import type { BuildJob, LogLine, QualityResult, SceneVersion, Settings } from "../shared/types";

export interface VersionCheck {
  ok: boolean;
  installed: string | null;
  pinned: string;
  message: string;
}

export interface UpdateStatus {
  current: string;
  minimum: string | null;
  latest: string | null;
  blocked: boolean;
  downloadUrl: string | null;
  message: string;
}

export interface CrestonBridge {
  settings: {
    get(): Promise<Settings>;
    save(s: Settings): Promise<string[]>;
    validate(s: Settings): Promise<string[]>;
  };
  renderers: { check(): Promise<{ blender: VersionCheck; ue5: VersionCheck }> };
  engine: { ping(): Promise<Record<string, unknown>> };
  auth: {
    session(s: { accessToken: string; userId: string } | null): Promise<{ ok: boolean; role: string | null; message?: string }>;
  };
  jobs: { list(): Promise<BuildJob[]> };
  scenes: { list(projectId: string): Promise<SceneVersion[]> };
  logs: { get(): Promise<LogLine[]> };
  uploads: {
    list(): Promise<Array<{ jobId: string; state: string; attempts: number; lastError: string | null }>>;
    drain(): Promise<unknown>;
  };
  update: { status(): Promise<UpdateStatus> };
  build: {
    next(renderer?: "threejs" | "ue5"): Promise<{
      ok: boolean;
      code?: string;
      message?: string;
      outcome?: { jobId: string; projectId: string; sceneVersionId: string; quality: QualityResult } | null;
    }>;
    cancel(): Promise<void>;
  };
  publish(args: { projectId: string; sceneVersionId: string; overrideReason: string | null }): Promise<{ ok: boolean; message?: string }>;
  openPath(p: string): Promise<string>;
  on(channel: "log" | "job" | "update", fn: (payload: unknown) => void): () => void;
}

declare global {
  interface Window {
    creston: CrestonBridge;
  }
}

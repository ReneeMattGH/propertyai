import { spawn, type ChildProcess } from "node:child_process";
import { JobError, type JobErrorCode, JOB_ERROR_CODES } from "../shared/errors";
import { track } from "./processes";

/**
 * Client for floor_plan_reconstruction/sidecar.py: newline-delimited JSON over
 * the child's stdin/stdout. No port is opened, so nothing else on the machine
 * can drive the engine. The sidecar is a separate Python process; if it dies
 * it is restarted on the next request and in-flight requests fail with
 * RENDERER_FAILED-style INTERNAL errors rather than hanging.
 */
export interface SidecarProgress {
  stage: string;
  label: string;
  progress: number;
  message: string;
}

interface Pending {
  resolve: (value: unknown) => void;
  reject: (err: Error) => void;
  onProgress?: (p: SidecarProgress) => void;
}

export type SpawnFn = (command: string, args: string[], opts: { cwd: string; env: NodeJS.ProcessEnv }) => ChildProcess;

export interface SidecarOptions {
  python: string;
  engineDir: string;
  onLog?: (line: string) => void;
  spawnFn?: SpawnFn;
  readyTimeoutMs?: number;
}

export class Sidecar {
  private child: ChildProcess | null = null;
  private ready: Promise<void> | null = null;
  private pending = new Map<string, Pending>();
  private nextId = 1;
  private buffer = "";

  constructor(private readonly opts: SidecarOptions) {}

  get running(): boolean {
    return !!this.child && this.child.exitCode === null && !this.child.killed;
  }

  start(): Promise<void> {
    if (this.ready && this.running) return this.ready;
    const spawnFn: SpawnFn =
      this.opts.spawnFn ?? ((cmd, args, o) => spawn(cmd, args, { ...o, windowsHide: true, stdio: ["pipe", "pipe", "pipe"] }));
    const child = track(
      spawnFn(this.opts.python, ["-u", "sidecar.py"], {
        cwd: this.opts.engineDir,
        env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUNBUFFERED: "1" },
      }),
    );
    this.child = child;
    this.buffer = "";
    this.ready = new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        reject(new JobError("INTERNAL", "Engine sidecar did not start in time."));
        child.kill();
      }, this.opts.readyTimeoutMs ?? 60_000);
      const onReady = () => {
        clearTimeout(timer);
        resolve();
      };
      child.once("error", (err) => {
        clearTimeout(timer);
        reject(new JobError("INTERNAL", `Could not start the engine sidecar: ${err.message}`));
      });
      this.onReadyOnce = onReady;
    });
    child.stdout?.on("data", (chunk: Buffer) => this.feed(chunk.toString("utf8")));
    child.stderr?.on("data", (chunk: Buffer) => {
      for (const line of chunk.toString("utf8").split(/\r?\n/)) if (line) this.opts.onLog?.(line);
    });
    child.once("exit", (code) => {
      const err = new JobError("INTERNAL", `Engine sidecar exited (code ${code}).`);
      for (const p of this.pending.values()) p.reject(err);
      this.pending.clear();
      if (this.child === child) {
        this.child = null;
        this.ready = null;
      }
    });
    return this.ready;
  }

  private onReadyOnce: (() => void) | null = null;

  private feed(text: string): void {
    this.buffer += text;
    const lines = this.buffer.split("\n");
    this.buffer = lines.pop() ?? "";
    for (const raw of lines) {
      const line = raw.trim();
      if (!line) continue;
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(line);
      } catch {
        this.opts.onLog?.(`[sidecar stdout] ${line}`);
        continue;
      }
      this.dispatch(msg);
    }
  }

  private dispatch(msg: Record<string, unknown>): void {
    if (msg.event === "ready") {
      this.onReadyOnce?.();
      this.onReadyOnce = null;
      return;
    }
    const id = msg.id == null ? "" : String(msg.id);
    const pending = this.pending.get(id);
    if (!pending) return;
    if (msg.event === "progress") {
      pending.onProgress?.({
        stage: String(msg.stage ?? ""),
        label: String(msg.label ?? ""),
        progress: Number(msg.progress ?? 0),
        message: String(msg.message ?? ""),
      });
      return;
    }
    this.pending.delete(id);
    if (msg.event === "result") pending.resolve(msg.result);
    else {
      const code = String(msg.error_code ?? "INTERNAL");
      const known = (code in JOB_ERROR_CODES ? code : "INTERNAL") as JobErrorCode;
      pending.reject(new JobError(known, String(msg.message ?? "Engine error"), (msg.detail as Record<string, unknown>) ?? {}));
    }
  }

  async request<T = unknown>(method: string, params: Record<string, unknown> = {}, onProgress?: (p: SidecarProgress) => void): Promise<T> {
    await this.start();
    const id = String(this.nextId++);
    const child = this.child;
    if (!child?.stdin) throw new JobError("INTERNAL", "Engine sidecar is not running.");
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { resolve: resolve as (v: unknown) => void, reject, onProgress });
      child.stdin!.write(JSON.stringify({ id, method, params }) + "\n");
    });
  }

  async stop(): Promise<void> {
    const child = this.child;
    if (!child) return;
    await new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        child.kill();
        resolve();
      }, 10_000);
      child.once("exit", () => {
        clearTimeout(timer);
        resolve();
      });
      try {
        child.stdin?.write(JSON.stringify({ id: "bye", method: "shutdown" }) + "\n");
        child.stdin?.end();
      } catch {
        child.kill();
      }
    });
  }
}

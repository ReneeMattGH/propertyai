import { spawn, type ChildProcess } from "node:child_process";

/**
 * Every child process the app starts (sidecar, Blender, UE5) goes through
 * here so that quitting the app, cancelling a build or a timeout always kills
 * it. Nothing is ever embedded: these are separate OS processes.
 */
export interface RunOptions {
  cwd?: string;
  env?: NodeJS.ProcessEnv;
  timeoutMs?: number;
  onLine?: (line: string, stream: "stdout" | "stderr") => void;
  signal?: AbortSignal;
}

export interface RunResult {
  code: number | null;
  stdout: string;
  stderr: string;
  timedOut: boolean;
  cancelled: boolean;
}

const live = new Set<ChildProcess>();

export function killAll(): void {
  for (const child of live) {
    try {
      child.kill();
    } catch {
      /* already gone */
    }
  }
  live.clear();
}

export function track(child: ChildProcess): ChildProcess {
  live.add(child);
  child.once("exit", () => live.delete(child));
  return child;
}

export function runProcess(command: string, args: string[], opts: RunOptions = {}): Promise<RunResult> {
  return new Promise((resolve, reject) => {
    let child: ChildProcess;
    try {
      child = track(spawn(command, args, { cwd: opts.cwd, env: opts.env ?? process.env, windowsHide: true, shell: false }));
    } catch (err) {
      reject(err);
      return;
    }
    let stdout = "";
    let stderr = "";
    let timedOut = false;
    let cancelled = false;
    const buffers = { stdout: "", stderr: "" };
    const feed = (stream: "stdout" | "stderr", chunk: Buffer) => {
      const text = chunk.toString("utf8");
      if (stream === "stdout") stdout += text;
      else stderr += text;
      if (stdout.length > 4_000_000) stdout = stdout.slice(-2_000_000);
      if (stderr.length > 4_000_000) stderr = stderr.slice(-2_000_000);
      buffers[stream] += text;
      const lines = buffers[stream].split(/\r?\n/);
      buffers[stream] = lines.pop() ?? "";
      for (const line of lines) opts.onLine?.(line, stream);
    };
    child.stdout?.on("data", (c: Buffer) => feed("stdout", c));
    child.stderr?.on("data", (c: Buffer) => feed("stderr", c));
    const timer = opts.timeoutMs
      ? setTimeout(() => {
          timedOut = true;
          child.kill();
        }, opts.timeoutMs)
      : null;
    const onAbort = () => {
      cancelled = true;
      child.kill();
    };
    opts.signal?.addEventListener("abort", onAbort, { once: true });
    child.once("error", (err) => {
      if (timer) clearTimeout(timer);
      reject(err);
    });
    child.once("close", (code) => {
      if (timer) clearTimeout(timer);
      opts.signal?.removeEventListener("abort", onAbort);
      for (const stream of ["stdout", "stderr"] as const) {
        if (buffers[stream]) opts.onLine?.(buffers[stream], stream);
      }
      resolve({ code, stdout, stderr, timedOut, cancelled });
    });
  });
}

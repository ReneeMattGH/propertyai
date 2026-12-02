import { mkdtempSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { ApiError, type AdminApi } from "../src/main/api";
import { backoffMs, UploadQueue } from "../src/main/uploadQueue";

function fakeApi(opts: { failPuts?: number; completeError?: ApiError } = {}) {
  let failPuts = opts.failPuts ?? 0;
  const calls: string[] = [];
  const api = {
    advance: async () => (calls.push("advance"), {}),
    uploadUrls: async (_j: string, sv: string, files: string[]) => {
      calls.push(`urls:${files.join(",")}`);
      return { uploads: Object.fromEntries(files.map((f) => [f, { signedUrl: `https://x/${f}`, path: `org/proj/${sv}/${f}` }])) };
    },
    putSigned: async (url: string) => {
      if (failPuts-- > 0) throw new ApiError("Network error: offline", 0, "UPLOAD_FAILED");
      calls.push(`put:${url.split("/").pop()}`);
      return "uploaded";
    },
    complete: async () => {
      if (opts.completeError) throw opts.completeError;
      calls.push("complete");
      return {};
    },
    mirror: async () => (calls.push("mirror"), {}),
    fail: async (_j: string, code: string) => (calls.push(`fail:${code}`), {}),
  };
  return { api: api as unknown as AdminApi, calls };
}

function setup(api: AdminApi) {
  const dir = mkdtempSync(path.join(os.tmpdir(), "uq-"));
  const glb = path.join(dir, "scene.glb");
  const val = path.join(dir, "validation.json");
  writeFileSync(glb, "glb");
  writeFileSync(val, "{}");
  let now = 1_000;
  const q = new UploadQueue(path.join(dir, "queue.json"), api, () => undefined, () => now);
  const task = {
    jobId: "job",
    projectId: "proj",
    sceneVersionId: "sv",
    files: { "scene.glb": glb, "validation.json": val },
    validationReport: { passed: true },
    quality: { passed: true },
    sceneSpecVersion: "1.0.0",
  };
  return { q, task, dir, tick: (ms: number) => (now += ms) };
}

describe("offline upload queue", () => {
  it("retries with fresh URLs, skips files already up, then completes", async () => {
    const { api, calls } = fakeApi({ failPuts: 1 });
    const { q, task, tick, dir } = setup(api);
    await q.enqueue(task);
    expect(await q.drain()).toEqual([]);
    expect(q.list()[0].attempts).toBe(1);
    expect(await q.drain()).toEqual([]); // not due yet (backoff)
    tick(backoffMs(1));
    const done = await q.drain();
    expect(done).toHaveLength(1);
    expect(calls.filter((c) => c.startsWith("urls:"))).toEqual(["urls:scene.glb,validation.json", "urls:scene.glb,validation.json"]);
    expect(calls).toContain("complete");

    // persisted: a fresh queue on the same file has nothing left to do
    const again = new UploadQueue(path.join(dir, "queue.json"), api, () => undefined);
    await again.load();
    expect(again.list()).toEqual([]);
  });

  it("stops and fails the job when the lease is lost", async () => {
    const { api, calls } = fakeApi({ completeError: new ApiError("LEASE_LOST: gone", 400, "LEASE_LOST") });
    const { q, task } = setup(api);
    await q.enqueue(task);
    await q.drain();
    expect(q.list()[0].state).toBe("failed");
    expect(calls).toContain("fail:UPLOAD_FAILED");
  });
});

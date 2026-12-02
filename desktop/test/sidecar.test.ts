import { existsSync } from "node:fs";
import path from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { Sidecar } from "../src/main/sidecar";

const python = process.env.CRESTON_TEST_PYTHON ?? "/home/user/venv/bin/python";
const engineDir = path.resolve(__dirname, "..", "..", "floor_plan_reconstruction");
const run = existsSync(python) ? describe : describe.skip;

run("Python sidecar over stdio (real process)", () => {
  const sidecar = new Sidecar({ python, engineDir });
  afterAll(() => sidecar.stop());

  it("answers ping with the contract versions", async () => {
    const res = await sidecar.request<{ protocol: number; contracts: { scene_spec: string } }>("ping");
    expect(res.protocol).toBe(1);
    expect(res.contracts.scene_spec).toMatch(/^1\./);
  });

  it("reports structured errors", async () => {
    await expect(sidecar.request("build_scene", { project_id: "p", run_id: "r", document_paths: ["/nope.png"] })).rejects.toMatchObject({
      code: "SOURCE_MISSING",
    });
    await expect(sidecar.request("no_such_method")).rejects.toMatchObject({ code: "INTERNAL" });
  });

  it("runs requests concurrently", async () => {
    const results = await Promise.all([sidecar.request("ping"), sidecar.request("ping"), sidecar.request("ping")]);
    expect(results).toHaveLength(3);
  });

  it("restarts after the process dies", async () => {
    await sidecar.stop();
    expect(sidecar.running).toBe(false);
    const res = await sidecar.request<{ protocol: number }>("ping");
    expect(res.protocol).toBe(1);
  });
});

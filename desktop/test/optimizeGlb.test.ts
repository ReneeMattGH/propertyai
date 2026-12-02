import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { optimizeGlb } from "../src/main/optimizeGlb";

const baked = process.env.CRESTON_BAKED_GLB ?? "/tmp/claude-0/bout/scene.glb";
const run = existsSync(baked) ? describe : describe.skip;

run("GLB optimiser on a real Blender build", () => {
  it("compresses geometry with meshopt and keeps the lightmaps linked", async () => {
    const out = path.join(mkdtempSync(path.join(os.tmpdir(), "opt-")), "scene.glb");
    const { before, after } = await optimizeGlb(baked, out);
    expect(after.extensionsUsed).toContain("EXT_meshopt_compression");
    expect(after.triangles).toBe(before.triangles);
    expect(after.bytes).toBeLessThan(before.bytes);
    expect(after.lightmapPages).toBeGreaterThan(0);
    const blob = readFileSync(out);
    const json = JSON.parse(blob.subarray(20, 20 + blob.readUInt32LE(12)).toString());
    const lm = json.extras.crestionLightmap;
    expect(json.textures[lm.texture].name).toBe("crestion_lightmap_0");
    expect(json.images[json.textures[lm.texture].source].name).toBe("crestion_lightmap_0");
    expect(json.extras.crestionRender.toneMapping).toBe("ACESFilmic");
  }, 120_000);
});

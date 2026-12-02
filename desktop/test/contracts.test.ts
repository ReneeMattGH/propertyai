import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { ContractValidator } from "../src/main/contracts";
import { JOB_ERROR_CODES } from "../src/shared/errors";

const repo = path.resolve(__dirname, "..", "..");
const validator = new ContractValidator(path.join(repo, "contracts", "v1"));
const example = (name: string) =>
  JSON.parse(readFileSync(path.join(repo, "contracts", "examples", "villa", `${name}.json`), "utf8"));

describe("contracts", () => {
  it("accepts the engine's real villa scene_spec and plan", async () => {
    expect(await validator.problems("scene_spec", example("scene_spec"))).toEqual([]);
    expect(await validator.problems("plan", example("plan"))).toEqual([]);
  });

  it("refuses a scene_spec with a wall missing its thickness", async () => {
    const spec = example("scene_spec");
    delete spec.walls[0].thickness_m;
    await expect(validator.require("scene_spec", spec)).rejects.toMatchObject({ code: "CONTRACT_INVALID" });
  });

  it("uses the same error codes as the Python engine", () => {
    const py = readFileSync(path.join(repo, "floor_plan_reconstruction", "engine", "errors.py"), "utf8");
    const codes = [...py.matchAll(/"([A-Z_]+)":\s*(True|False)/g)].map((m) => [m[1], m[2] === "True"]);
    expect(Object.fromEntries(codes)).toEqual(JOB_ERROR_CODES);
  });
});

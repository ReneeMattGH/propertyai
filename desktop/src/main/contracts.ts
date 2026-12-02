import { promises as fs } from "node:fs";
import path from "node:path";
import Ajv2020 from "ajv/dist/2020";
import addFormats from "ajv-formats";
import { JobError } from "../shared/errors";

/**
 * Validates contract documents against contracts/v1/*.schema.json before they
 * cross into Blender, UE5 or storage. The same schemas the Python engine uses.
 */
export type ContractName = "plan" | "scene_spec" | "catalogue_item";

export class ContractValidator {
  private ajv = new Ajv2020({ allErrors: true, strict: false });
  private loaded = new Map<ContractName, ReturnType<Ajv2020["compile"]>>();

  constructor(private readonly contractsDir: string) {
    addFormats(this.ajv);
  }

  private async validator(name: ContractName) {
    let fn = this.loaded.get(name);
    if (!fn) {
      const schema = JSON.parse(await fs.readFile(path.join(this.contractsDir, `${name}.schema.json`), "utf8"));
      fn = this.ajv.compile(schema);
      this.loaded.set(name, fn);
    }
    return fn;
  }

  async problems(name: ContractName, doc: unknown): Promise<string[]> {
    const fn = await this.validator(name);
    if (fn(doc)) return [];
    return (fn.errors ?? []).map((e) => `${e.instancePath || "/"} ${e.message ?? "invalid"}`);
  }

  async require(name: ContractName, doc: unknown): Promise<void> {
    const problems = await this.problems(name, doc);
    if (problems.length) {
      throw new JobError("CONTRACT_INVALID", `${name} does not match its schema: ${problems.slice(0, 5).join("; ")}`, { problems });
    }
  }

  async requireFile(name: ContractName, file: string): Promise<Record<string, unknown>> {
    const doc = JSON.parse(await fs.readFile(file, "utf8"));
    await this.require(name, doc);
    return doc;
  }
}

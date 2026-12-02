import { createHash } from "node:crypto";
import { createReadStream, promises as fs } from "node:fs";
import path from "node:path";

/**
 * Local cache of catalogue GLBs (catalogue/{item_id}/{lod}/model.glb). Entries
 * are keyed by the item's published sha256: when the catalogue publishes a new
 * hash the cached file is invalid and is fetched again; a file whose bytes no
 * longer hash to the recorded value is treated as missing. Items without a
 * hash (today's procedural furniture) are not cached; the engine generates them.
 */
export interface CacheEntry {
  path: string;
  sha256: string;
  bytes: number;
  fetchedAt: string;
}

export type Fetcher = (remotePath: string) => Promise<Uint8Array>;

export async function sha256File(file: string): Promise<string> {
  const hash = createHash("sha256");
  await new Promise<void>((resolve, reject) => {
    createReadStream(file).on("data", (c) => hash.update(c)).on("end", () => resolve()).on("error", reject);
  });
  return hash.digest("hex");
}

export class AssetCache {
  private index: Record<string, CacheEntry> | null = null;

  constructor(private readonly dir: string, private readonly fetcher: Fetcher) {}

  private get indexFile() {
    return path.join(this.dir, "index.json");
  }

  private async load(): Promise<Record<string, CacheEntry>> {
    if (this.index) return this.index;
    try {
      this.index = JSON.parse(await fs.readFile(this.indexFile, "utf8"));
    } catch {
      this.index = {};
    }
    return this.index!;
  }

  private async persist(): Promise<void> {
    await fs.mkdir(this.dir, { recursive: true });
    const tmp = `${this.indexFile}.tmp`;
    await fs.writeFile(tmp, JSON.stringify(this.index, null, 2));
    await fs.rename(tmp, this.indexFile);
  }

  /** Returns a local path whose bytes hash to `sha256`, downloading if needed. */
  async ensure(remotePath: string, sha256: string): Promise<string> {
    if (!/^[0-9a-f]{64}$/.test(sha256)) throw new Error(`No valid sha256 for ${remotePath}.`);
    if (remotePath.includes("..")) throw new Error(`Refusing path ${remotePath}.`);
    const index = await this.load();
    const cached = index[remotePath];
    if (cached && cached.sha256 === sha256) {
      try {
        if ((await sha256File(cached.path)) === sha256) return cached.path;
      } catch {
        /* missing: fetch again */
      }
    }
    const bytes = await this.fetcher(remotePath);
    const actual = createHash("sha256").update(bytes).digest("hex");
    if (actual !== sha256) throw new Error(`Downloaded ${remotePath} hashes to ${actual}, expected ${sha256}.`);
    const target = path.join(this.dir, ...remotePath.split("/").filter(Boolean), sha256.slice(0, 12), path.basename(remotePath));
    await fs.mkdir(path.dirname(target), { recursive: true });
    await fs.writeFile(`${target}.part`, bytes);
    await fs.rename(`${target}.part`, target);
    index[remotePath] = { path: target, sha256, bytes: bytes.byteLength, fetchedAt: new Date().toISOString() };
    await this.persist();
    return target;
  }

  /** Drops entries whose hash no longer matches the catalogue. */
  async invalidate(current: Record<string, string>): Promise<string[]> {
    const index = await this.load();
    const dropped: string[] = [];
    for (const [key, entry] of Object.entries(index)) {
      if (current[key] !== entry.sha256) {
        delete index[key];
        await fs.rm(entry.path, { force: true });
        dropped.push(key);
      }
    }
    if (dropped.length) await this.persist();
    return dropped;
  }

  async entries(): Promise<Record<string, CacheEntry>> {
    return { ...(await this.load()) };
  }
}

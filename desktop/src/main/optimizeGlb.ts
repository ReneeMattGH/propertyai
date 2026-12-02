import { promises as fs } from "node:fs";
import { Document, Logger, NodeIO, type Texture } from "@gltf-transform/core";
import { ALL_EXTENSIONS, EXTMeshoptCompression } from "@gltf-transform/extensions";
import { dedup, reorder, quantize, weld } from "@gltf-transform/functions";

/**
 * GLB optimisation after Blender: welds and dedups, reorders for the vertex
 * cache, quantises and compresses geometry with EXT_meshopt_compression, and
 * measures the result against the budgets (triangles, draw calls, texture
 * memory, size). Textures stay WebP (EXT_texture_webp, from Blender); KTX2 is
 * not produced because it needs the KTX-Software `toktx` binary, which the
 * build machine does not have (see VISUAL_QUALITY_REPORT.md).
 *
 * The lightmaps live in images referenced from extras, not from materials, so
 * after writing we re-create their texture entries and re-point the extras.
 */

// meshoptimizer is ESM-only; Electron 33's Node cannot require() it. With
// "module": "Node16" TypeScript keeps this a real dynamic import().
const loadMeshopt = () => import("meshoptimizer");

export interface GlbStats {
  bytes: number;
  triangles: number;
  primitives: number;
  meshes: number;
  materials: number;
  textures: Array<{ name: string; width: number; height: number; mimeType: string; bytes: number }>;
  textureMemoryBytes: number;
  extensionsUsed: string[];
  lightmapPages: number;
  ktx2: boolean;
}

export async function makeIo(): Promise<NodeIO> {
  const { MeshoptEncoder, MeshoptDecoder } = await loadMeshopt();
  await MeshoptEncoder.ready;
  await MeshoptDecoder.ready;
  return new NodeIO().setLogger(new Logger(Logger.Verbosity.ERROR)).registerExtensions(ALL_EXTENSIONS).registerDependencies({
    "meshopt.encoder": MeshoptEncoder,
    "meshopt.decoder": MeshoptDecoder,
  });
}

export function imageSize(bytes: Uint8Array, mimeType: string): { width: number; height: number } {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (mimeType === "image/png" && bytes.length > 24) return { width: dv.getUint32(16), height: dv.getUint32(20) };
  if (mimeType === "image/webp" && bytes.length > 30) {
    const fourcc = String.fromCharCode(...bytes.slice(12, 16));
    if (fourcc === "VP8 ") return { width: dv.getUint16(26, true) & 0x3fff, height: dv.getUint16(28, true) & 0x3fff };
    if (fourcc === "VP8L") {
      const b = dv.getUint32(21, true);
      return { width: (b & 0x3fff) + 1, height: ((b >> 14) & 0x3fff) + 1 };
    }
    if (fourcc === "VP8X") {
      const w = 1 + (bytes[24] | (bytes[25] << 8) | (bytes[26] << 16));
      const h = 1 + (bytes[27] | (bytes[28] << 8) | (bytes[29] << 16));
      return { width: w, height: h };
    }
  }
  if (mimeType === "image/jpeg") {
    let i = 2;
    while (i < bytes.length) {
      if (bytes[i] !== 0xff) break;
      const marker = bytes[i + 1];
      const len = dv.getUint16(i + 2);
      if (marker >= 0xc0 && marker <= 0xc3) return { width: dv.getUint16(i + 7), height: dv.getUint16(i + 5) };
      i += 2 + len;
    }
  }
  return { width: 0, height: 0 };
}

export function measure(doc: Document, bytes: number): GlbStats {
  const root = doc.getRoot();
  let triangles = 0;
  let primitives = 0;
  for (const mesh of root.listMeshes()) {
    for (const prim of mesh.listPrimitives()) {
      primitives += 1;
      const idx = prim.getIndices();
      const pos = prim.getAttribute("POSITION");
      triangles += Math.floor((idx ? idx.getCount() : pos?.getCount() ?? 0) / 3);
    }
  }
  // Draw calls: one per primitive per node instance.
  let drawCalls = 0;
  for (const node of root.listNodes()) drawCalls += node.getMesh()?.listPrimitives().length ?? 0;
  const textures = root.listTextures().map((t: Texture) => {
    const image = t.getImage() ?? new Uint8Array();
    const mimeType = t.getMimeType();
    return { name: t.getName(), ...imageSize(image, mimeType), mimeType, bytes: image.byteLength };
  });
  // RGBA8 in GPU memory plus a full mip chain (x4/3).
  const textureMemoryBytes = textures.reduce((sum, t) => sum + Math.round(t.width * t.height * 4 * (4 / 3)), 0);
  return {
    bytes,
    triangles,
    primitives: Math.max(primitives, drawCalls),
    meshes: root.listMeshes().length,
    materials: root.listMaterials().length,
    textures,
    textureMemoryBytes,
    extensionsUsed: root.listExtensionsUsed().map((e) => e.extensionName),
    lightmapPages: textures.filter((t) => t.name.startsWith("crestion_lightmap")).length,
    ktx2: root.listExtensionsUsed().some((e) => e.extensionName === "KHR_texture_basisu"),
  };
}

/** Re-attach lightmap textures (images named crestion_lightmap_N) to the extras. */
export function relinkLightmaps(glb: Uint8Array): Uint8Array {
  const dv = new DataView(glb.buffer, glb.byteOffset, glb.byteLength);
  const jsonLen = dv.getUint32(12, true);
  const json = JSON.parse(new TextDecoder().decode(glb.slice(20, 20 + jsonLen)));
  const rest = glb.slice(20 + jsonLen);
  const images: Array<{ name?: string }> = json.images ?? [];
  const pages: Record<number, number> = {};
  images.forEach((img, i) => {
    const m = /^crestion_lightmap_(\d+)$/.exec(img.name ?? "");
    if (m) pages[Number(m[1])] = i;
  });
  if (!Object.keys(pages).length) return glb;
  json.samplers = json.samplers ?? [];
  json.textures = json.textures ?? [];
  json.samplers.push({ magFilter: 9729, minFilter: 9987, wrapS: 33071, wrapT: 33071 });
  const sampler = json.samplers.length - 1;
  const textureFor: Record<number, number> = {};
  for (const [page, image] of Object.entries(pages)) {
    json.textures.push({ source: image, sampler, name: `crestion_lightmap_${page}` });
    textureFor[Number(page)] = json.textures.length - 1;
  }
  const extras = (json.extras = json.extras ?? {});
  const list = (extras.crestionLightmaps ?? []) as Array<{ page: number; texture: number }>;
  for (const lm of list) lm.texture = textureFor[lm.page ?? 0] ?? lm.texture;
  if (extras.crestionLightmap) extras.crestionLightmap.texture = textureFor[extras.crestionLightmap.page ?? 0];
  let enc = new TextEncoder().encode(JSON.stringify(json));
  const pad = (4 - (enc.length % 4)) % 4;
  if (pad) {
    const padded = new Uint8Array(enc.length + pad);
    padded.set(enc);
    padded.fill(0x20, enc.length);
    enc = padded;
  }
  const out = new Uint8Array(12 + 8 + enc.length + rest.length);
  const odv = new DataView(out.buffer);
  odv.setUint32(0, 0x46546c67, true);
  odv.setUint32(4, 2, true);
  odv.setUint32(8, out.length, true);
  odv.setUint32(12, enc.length, true);
  odv.setUint32(16, 0x4e4f534a, true);
  out.set(enc, 20);
  out.set(rest, 20 + enc.length);
  return out;
}

export async function optimizeGlb(input: string, output: string): Promise<{ before: GlbStats; after: GlbStats }> {
  const io = await makeIo();
  const raw = new Uint8Array(await fs.readFile(input));
  const doc = await io.readBinary(raw);
  doc.setLogger(new Logger(Logger.Verbosity.ERROR));
  const before = measure(doc, raw.byteLength);
  const { MeshoptEncoder } = await loadMeshopt();
  await doc.transform(
    dedup(),
    weld(),
    reorder({ encoder: MeshoptEncoder, target: "size" }),
    quantize({ quantizePosition: 14, quantizeNormal: 10, quantizeTexcoord: 14 }),
  );
  doc.createExtension(EXTMeshoptCompression).setRequired(true).setEncoderOptions({
    method: EXTMeshoptCompression.EncoderMethod.QUANTIZE,
  });
  const written = relinkLightmaps(await io.writeBinary(doc));
  await fs.writeFile(output, written);
  const after = measure(await io.readBinary(written), written.byteLength);
  return { before, after };
}

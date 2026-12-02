import * as THREE from "three";
import type { GLTF } from "three/examples/jsm/loaders/GLTFLoader.js";

/**
 * Render settings for a Creston-built scene, read from the GLB's
 * extras.crestionRender. The client viewer (WorldSmith DeliveredWorld.tsx)
 * applies the same rules; keep the two in step.
 */
export interface CrestonRender {
  version: number;
  preset: string;
  toneMapping: "ACESFilmic" | "Neutral" | "AgX";
  exposure: number;
  outputColorSpace: "srgb";
  environmentIntensity: number;
  lightmapPrimary: boolean;
  views: Array<{ id: string; room: number; eye: [number, number, number]; target: [number, number, number]; fov_deg: number }>;
}

interface LightmapInfo {
  version: number;
  texture: number;
  texCoord?: number;
  intensity: number;
  page?: number;
}

export const TONE_MAPPING = {
  ACESFilmic: THREE.ACESFilmicToneMapping,
  Neutral: THREE.NeutralToneMapping,
  AgX: THREE.AgXToneMapping,
} as const;

/** Applies tone mapping, exposure and lightmaps. Returns how many lightmap pages were bound. */
export async function applyCrestonRender(
  renderer: THREE.WebGLRenderer,
  scene: THREE.Scene,
  gltf: GLTF,
  render: CrestonRender,
): Promise<number> {
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = TONE_MAPPING[render.toneMapping] ?? THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = render.exposure ?? 1;
  scene.environmentIntensity = render.environmentIntensity ?? 1;

  const json = gltf.parser.json as { extras?: { crestionLightmaps?: LightmapInfo[]; crestionLightmap?: LightmapInfo } };
  const infos = json.extras?.crestionLightmaps ?? (json.extras?.crestionLightmap ? [json.extras.crestionLightmap] : []);
  const pages = new Map<number, { texture: THREE.Texture; intensity: number }>();
  for (const info of infos) {
    const texture = (await gltf.parser.getDependency("texture", info.texture)) as THREE.Texture;
    texture.channel = info.texCoord ?? 1;
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.flipY = false;
    texture.needsUpdate = true;
    pages.set(info.page ?? 0, { texture, intensity: info.intensity });
  }
  if (!pages.size) return 0;
  scene.traverse((o) => {
    const mesh = o as THREE.Mesh;
    if (!mesh.isMesh) return;
    for (const m of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) {
      const std = m as THREE.MeshStandardMaterial;
      if (!std.isMeshStandardMaterial || std.transparent) continue;
      const page = pages.get(Number(std.userData.crestionLightmapPage ?? 0)) ?? pages.get(0)!;
      std.lightMap = page.texture;
      std.lightMapIntensity = page.intensity;
      // Baked light is the primary light; the environment only adds reflections.
      std.envMapIntensity = 1; // scene.environmentIntensity is already scaled to the baked light
      std.needsUpdate = true;
    }
  });
  return pages.size;
}

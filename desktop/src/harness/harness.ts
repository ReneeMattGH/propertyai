/**
 * Reference viewer harness. Renders a published-to-be GLB exactly the way the
 * client viewer renders a Creston-built scene (crestionRender extras: ACES
 * filmic, exposure, sRGB output, neutral room environment for reflections,
 * baked lightmaps as the primary light), then:
 *   - renders every fixed view from extras.crestionRender.views,
 *   - composes thumbnail.webp (spawn view) and regression.png (all views),
 *   - measures draw calls and triangles per view, texture memory, and frame
 *     time while turning on the spot.
 * Result goes to window.__HARNESS_RESULT for the Electron main process (or a
 * Playwright test) to collect.
 */
import * as THREE from "three";
import { GLTFLoader, type GLTF } from "three/examples/jsm/loaders/GLTFLoader.js";
import { MeshoptDecoder } from "three/examples/jsm/libs/meshopt_decoder.module.js";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { applyCrestonRender, type CrestonRender } from "./sceneSetup";

declare global {
  interface Window {
    __HARNESS_RESULT?: unknown;
  }
}

const W = 1280;
const H = 720;
const TILE_W = 480;
const TILE_H = 270;

function fail(message: string) {
  window.__HARNESS_RESULT = { ok: false, message };
}

async function main() {
  const params = new URLSearchParams(location.search);
  const glbUrl = params.get("glb");
  const perfFrames = Number(params.get("frames") ?? 180);
  if (!glbUrl) return fail("No ?glb= given.");

  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true, powerPreference: "high-performance" });
  renderer.setPixelRatio(1);
  renderer.setSize(W, H);
  document.body.appendChild(renderer.domElement);
  const gl = renderer.getContext();
  const dbg = gl.getExtension("WEBGL_debug_renderer_info");
  const gpu = dbg ? String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)) : String(gl.getParameter(gl.RENDERER));

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xbfd4e6);
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

  const loader = new GLTFLoader().setMeshoptDecoder(MeshoptDecoder);
  const started = performance.now();
  const gltf: GLTF = await loader.loadAsync(glbUrl);
  const loadMs = performance.now() - started;
  scene.add(gltf.scene);
  const extras = (gltf.parser.json as { extras?: { crestionRender?: CrestonRender } }).extras ?? {};
  const render = extras.crestionRender;
  if (!render) return fail("GLB has no extras.crestionRender: not a Creston-built scene.");
  const lightmaps = await applyCrestonRender(renderer, scene, gltf, render);
  if (params.get("exposure")) renderer.toneMappingExposure = Number(params.get("exposure")); // calibration only

  const camera = new THREE.PerspectiveCamera(60, W / H, 0.05, 300);
  const placeCamera = (v: CrestonRender["views"][number]) => {
    const hfov = THREE.MathUtils.degToRad(v.fov_deg ?? 68);
    camera.fov = THREE.MathUtils.radToDeg(2 * Math.atan(Math.tan(hfov / 2) / camera.aspect));
    camera.position.set(...v.eye);
    camera.lookAt(new THREE.Vector3(...v.target));
    camera.updateProjectionMatrix();
  };

  // Texture memory: every texture the GPU holds, RGBA8 plus mips.
  let textureBytes = 0;
  const seen = new Set<THREE.Texture>();
  scene.traverse((o) => {
    const mesh = o as THREE.Mesh;
    if (!mesh.isMesh) return;
    for (const m of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) {
      for (const value of Object.values(m)) {
        const t = value as THREE.Texture;
        if (t && t.isTexture && !seen.has(t)) {
          seen.add(t);
          const img = t.image as { width?: number; height?: number } | undefined;
          if (img?.width && img?.height) textureBytes += img.width * img.height * 4 * (4 / 3);
        }
      }
    }
  });

  const sheet = document.createElement("canvas");
  const views = (render.views ?? []).slice(0, Number(params.get("maxViews") ?? 99));
  const cols = Math.min(3, Math.max(1, views.length));
  sheet.width = cols * TILE_W;
  sheet.height = Math.ceil(views.length / cols) * TILE_H;
  const sctx = sheet.getContext("2d")!;
  const perView: Array<Record<string, unknown>> = [];
  let thumbnail = "";
  for (const [i, v] of views.entries()) {
    placeCamera(v);
    renderer.info.reset();
    renderer.render(scene, camera);
    const calls = renderer.info.render.calls;
    const triangles = renderer.info.render.triangles;
    const tile = document.createElement("canvas");
    tile.width = TILE_W;
    tile.height = TILE_H;
    const tctx = tile.getContext("2d")!;
    tctx.drawImage(renderer.domElement, 0, 0, TILE_W, TILE_H);
    const px = tctx.getImageData(0, 0, TILE_W, TILE_H).data;
    let r = 0, g = 0, b = 0;
    for (let k = 0; k < px.length; k += 4) {
      r += px[k];
      g += px[k + 1];
      b += px[k + 2];
    }
    const n = px.length / 4;
    sctx.drawImage(tile, (i % cols) * TILE_W, Math.floor(i / cols) * TILE_H);
    perView.push({ id: v.id, room: v.room, drawCalls: calls, triangles, meanRgb: [r / n, g / n, b / n], tile: [i % cols, Math.floor(i / cols)] });
    if (i === 0) {
      const t = document.createElement("canvas");
      t.width = 640;
      t.height = 360;
      t.getContext("2d")!.drawImage(renderer.domElement, 0, 0, 640, 360);
      thumbnail = t.toDataURL("image/webp", 0.9);
    }
  }

  // Frame time: turn on the spot at the spawn view.
  const frameTimes: number[] = [];
  if (views.length && perfFrames > 0) {
    placeCamera(views[0]);
    const base = camera.quaternion.clone();
    await new Promise<void>((resolve) => {
      let last = performance.now();
      let k = 0;
      const tick = () => {
        const now = performance.now();
        if (k > 0) frameTimes.push(now - last);
        last = now;
        camera.quaternion.copy(base).multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), (k / perfFrames) * Math.PI * 2));
        renderer.render(scene, camera);
        k += 1;
        if (k > perfFrames) resolve();
        else requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    });
  }
  const sorted = [...frameTimes].sort((a, b) => a - b);
  const mean = sorted.length ? sorted.reduce((a, b) => a + b, 0) / sorted.length : 0;
  window.__HARNESS_RESULT = {
    ok: true,
    gpu,
    softwareRenderer: /swiftshader|llvmpipe|software|basic render/i.test(gpu),
    loadMs: Math.round(loadMs),
    resolution: [W, H],
    lightmaps,
    toneMapping: render.toneMapping,
    exposure: renderer.toneMappingExposure,
    textureMemoryBytes: Math.round(textureBytes),
    maxDrawCalls: Math.max(0, ...perView.map((v) => v.drawCalls as number)),
    maxTriangles: Math.max(0, ...perView.map((v) => v.triangles as number)),
    fps: mean ? Math.round((1000 / mean) * 10) / 10 : null,
    frameMsP95: sorted.length ? Math.round(sorted[Math.floor(sorted.length * 0.95)] * 10) / 10 : null,
    views: perView,
    sheetTile: [TILE_W, TILE_H, cols],
    thumbnail,
    regression: sheet.toDataURL("image/png"),
  };
}

main().catch((err) => fail(err instanceof Error ? err.message : String(err)));

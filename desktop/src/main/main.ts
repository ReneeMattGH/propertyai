import { app, BrowserWindow, ipcMain, shell } from "electron";
import path from "node:path";
import { asJobError } from "../shared/errors";
import type { LogLine, Settings } from "../shared/types";
import { AdminApi } from "./api";
import { runBlenderBuild } from "./blender";
import { BuildRunner } from "./buildRunner";
import { ContractValidator } from "./contracts";
import { killAll } from "./processes";
import { checkPin, detectBlenderVersion, detectUe5Version } from "./rendererVersions";
import { SettingsStore, validateSettings } from "./settings";
import { Sidecar } from "./sidecar";
import { evaluateUpdate, type UpdateStatus } from "./updateCheck";
import { UploadQueue } from "./uploadQueue";
import { optimizeGlb } from "./optimizeGlb";
import { runViewerHarness } from "./viewerHarness";
import { runUe5Build } from "./ue5";
import { promises as fsp } from "node:fs";

const STAFF_ROLES = new Set(["staff", "founder", "admin"]);

/** dist/main/main/main.js -> propertyai/ in development; resources/ when packaged. */
function resourcesRoot(): string {
  return app.isPackaged ? process.resourcesPath : path.resolve(__dirname, "..", "..", "..", "..");
}

let win: BrowserWindow | null = null;
let settings: Settings;
let sidecar: Sidecar | null = null;
let updateStatus: UpdateStatus | null = null;
const logs: LogLine[] = [];

function send(channel: string, payload: unknown) {
  win?.webContents.send(channel, payload);
}

function log(jobId: string | null, message: string, level: LogLine["level"] = "info") {
  const line: LogLine = { at: new Date().toISOString(), jobId, level, message };
  logs.push(line);
  if (logs.length > 5000) logs.splice(0, logs.length - 5000);
  send("log", line);
}

function getSidecar(): Sidecar {
  if (!sidecar) {
    sidecar = new Sidecar({
      python: settings.pythonExecutable,
      engineDir: settings.engineDir,
      onLog: (l) => log(null, `[engine] ${l}`),
    });
  }
  return sidecar;
}

async function bootstrap() {
  const store = new SettingsStore(path.join(app.getPath("userData"), "settings.json"));
  settings = await store.load();
  const api = new AdminApi(() => settings);
  const uploads = new UploadQueue(path.join(app.getPath("userData"), "upload-queue.json"), api, (jobId, m, level) =>
    log(jobId, m, level),
  );
  await uploads.load();
  const contracts = new ContractValidator(path.join(resourcesRoot(), "contracts", "v1"));
  const runner = new BuildRunner({
    api,
    get sidecar() {
      return getSidecar();
    },
    contracts,
    uploads,
    settings: () => settings,
    blenderScriptsDir: path.join(resourcesRoot(), "blender"),
    runBlender: runBlenderBuild,
    optimize: async (glb) => {
      const raw = glb.replace(/\.glb$/, ".unoptimised.glb");
      await fsp.rename(glb, raw);
      return optimizeGlb(raw, glb);
    },
    viewerCheck: (glb, outDir) => runViewerHarness(path.join(__dirname, "..", "..", "renderer", "harness.html"), glb, outDir),
    ue5ScriptsDir: path.join(resourcesRoot(), "ue5"),
    runUe5: runUe5Build,
    ue5Delivery: () => ({ delivery: settings.ue5.delivery ?? "packaged", streamUrl: settings.ue5.streamUrl ?? null }),
    log,
    onJob: (job) => send("job", job),
  });

  const checkUpdate = async () => {
    try {
      updateStatus = evaluateUpdate(app.getVersion(), await api.desktopVersionPolicy());
    } catch {
      updateStatus = evaluateUpdate(app.getVersion(), null);
    }
    send("update", updateStatus);
    return updateStatus;
  };

  ipcMain.handle("settings:get", () => settings);
  ipcMain.handle("settings:save", async (_e, next: Settings) => {
    const problems = await store.save(next);
    if (!problems.length) {
      settings = next;
      await sidecar?.stop();
      sidecar = null;
    }
    return problems;
  });
  ipcMain.handle("settings:validate", (_e, next: Settings) => validateSettings(next));
  ipcMain.handle("renderers:check", async () => ({
    blender: await checkPin("Blender", settings.blender, detectBlenderVersion),
    ue5: await checkPin("UE5", settings.ue5, detectUe5Version),
  }));
  ipcMain.handle("engine:ping", async () => getSidecar().request("ping"));

  ipcMain.handle("auth:session", async (_e, session: { accessToken: string; userId: string } | null) => {
    if (!session) {
      api.setAccessToken(null);
      return { ok: true, role: null };
    }
    api.setAccessToken(session.accessToken);
    const role = await api.myRole(session.userId).catch(() => null);
    if (!role || !STAFF_ROLES.has(role)) {
      api.setAccessToken(null);
      return { ok: false, role, message: "This app is for Creston staff. Your account does not have an admin role." };
    }
    await checkUpdate();
    return { ok: true, role };
  });

  ipcMain.handle("jobs:list", () => api.listJobs());
  ipcMain.handle("scenes:list", (_e, projectId: string) => api.sceneVersions(projectId));
  ipcMain.handle("logs:get", () => logs.slice(-1000));
  ipcMain.handle("uploads:list", () => uploads.list());
  ipcMain.handle("uploads:drain", () => uploads.drain());
  ipcMain.handle("update:status", () => updateStatus ?? checkUpdate());

  ipcMain.handle("build:next", async (_e, renderer: "threejs" | "ue5" = "threejs") => {
    const status = updateStatus ?? (await checkUpdate());
    if (status.blocked) return { ok: false, code: "INTERNAL", message: status.message };
    const pin = await checkPin("Blender", settings.blender, detectBlenderVersion);
    if (!pin.ok) return { ok: false, code: "RENDERER_VERSION_MISMATCH", message: pin.message };
    if (renderer === "ue5") {
      // Premium builds also need the pinned Unreal; standard builds never check it.
      const uePin = await checkPin("UE5", settings.ue5, detectUe5Version);
      if (!uePin.ok) return { ok: false, code: "RENDERER_VERSION_MISMATCH", message: uePin.message };
    }
    try {
      const outcome = await runner.buildNext(renderer === "ue5" ? "ue5" : "threejs");
      return outcome ? { ok: true, outcome } : { ok: true, outcome: null, message: "No approved jobs are waiting." };
    } catch (err) {
      const e = asJobError(err);
      return { ok: false, code: e.code, message: e.message };
    }
  });
  ipcMain.handle("build:cancel", () => runner.cancel());
  ipcMain.handle("publish", async (_e, args: { projectId: string; sceneVersionId: string; overrideReason: string | null }) => {
    try {
      return { ok: true, result: await api.publish(args.projectId, args.sceneVersionId, args.overrideReason) };
    } catch (err) {
      return { ok: false, message: (err as Error).message };
    }
  });
  ipcMain.handle("open:path", (_e, p: string) => shell.openPath(p));

  // Retry queued uploads every minute (offline queue).
  setInterval(() => {
    if (api.signedIn) void uploads.drain();
  }, 60_000);
}

function createWindow() {
  win = new BrowserWindow({
    width: 1360,
    height: 880,
    title: "Creston Admin",
    webPreferences: {
      preload: path.join(__dirname, "..", "preload", "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  const devUrl = process.env.VITE_DEV_SERVER_URL;
  if (devUrl) void win.loadURL(devUrl);
  else void win.loadFile(path.join(__dirname, "..", "..", "renderer", "index.html"));
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https:\/\//.test(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
}

app.whenReady().then(async () => {
  await bootstrap();
  createWindow();
});

app.on("before-quit", () => {
  void sidecar?.stop();
  killAll();
});
app.on("window-all-closed", () => {
  killAll();
  app.quit();
});

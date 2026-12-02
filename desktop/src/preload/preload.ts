import { contextBridge, ipcRenderer } from "electron";

/** The only bridge between the sandboxed renderer and the main process. */
const api = {
  settings: {
    get: () => ipcRenderer.invoke("settings:get"),
    save: (s: unknown) => ipcRenderer.invoke("settings:save", s),
    validate: (s: unknown) => ipcRenderer.invoke("settings:validate", s),
  },
  renderers: { check: () => ipcRenderer.invoke("renderers:check") },
  engine: { ping: () => ipcRenderer.invoke("engine:ping") },
  auth: { session: (s: unknown) => ipcRenderer.invoke("auth:session", s) },
  jobs: { list: () => ipcRenderer.invoke("jobs:list") },
  scenes: { list: (projectId: string) => ipcRenderer.invoke("scenes:list", projectId) },
  logs: { get: () => ipcRenderer.invoke("logs:get") },
  uploads: { list: () => ipcRenderer.invoke("uploads:list"), drain: () => ipcRenderer.invoke("uploads:drain") },
  update: { status: () => ipcRenderer.invoke("update:status") },
  build: { next: (renderer?: "threejs" | "ue5") => ipcRenderer.invoke("build:next", renderer ?? "threejs"), cancel: () => ipcRenderer.invoke("build:cancel") },
  publish: (args: unknown) => ipcRenderer.invoke("publish", args),
  openPath: (p: string) => ipcRenderer.invoke("open:path", p),
  on: (channel: "log" | "job" | "update", fn: (payload: unknown) => void) => {
    const handler = (_e: unknown, payload: unknown) => fn(payload);
    ipcRenderer.on(channel, handler);
    return () => ipcRenderer.removeListener(channel, handler);
  },
};

contextBridge.exposeInMainWorld("creston", api);

import { mkdirSync, mkdtempSync, writeFileSync, existsSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { copyTemplate, engineRoot, packageArgs, runUatPath, ue5Args } from "../src/main/ue5";

const pin = {
  executable: "/UE_5.4/Engine/Binaries/Win64/UnrealEditor-Cmd.exe",
  version: "5.4.4",
  projectTemplate: "/t/CrestonTemplate.uproject",
};

describe("UE5 premium path", () => {
  it("runs the import commandlet on the job's copy of the template with the version pin", () => {
    const args = ue5Args(
      { pin, scriptsDir: "/r/ue5", sceneSpecPath: "/w/spec.json", glbPath: "/w/scene.glb", validationPath: "/w/validation.json", outDir: "/w/ue5", delivery: "pixel_streaming", streamUrl: "https://s.example/p" },
      "/w/ue5/project/CrestonTemplate.uproject",
    );
    expect(args[0]).toBe("/w/ue5/project/CrestonTemplate.uproject");
    expect(args).toContain("-run=pythonscript");
    const script = args.find((a) => a.startsWith("-script="))!;
    for (const part of ["creston_import.py", "--spec=/w/spec.json", "--glb=/w/scene.glb", "--validation=/w/validation.json", "--delivery=pixel_streaming", "--expect-version=5.4.4", "--stream-url=https://s.example/p"]) {
      expect(script).toContain(part);
    }
  });

  it("packages with RunUAT from the pinned engine", () => {
    expect(engineRoot("/UE_5.4/Engine/Binaries/Win64/UnrealEditor-Cmd.exe")).toBe(path.resolve("/UE_5.4/Engine"));
    expect(runUatPath("/UE_5.4/Engine/Binaries/Win64/UnrealEditor-Cmd.exe")).toMatch(/Engine[\\/]Build[\\/]BatchFiles[\\/]RunUAT\.(bat|sh)$/);
    const args = packageArgs("/w/p/CrestonTemplate.uproject", "/w/archive", "/Game/Creston/Scenes/x/L_x");
    expect(args).toEqual(expect.arrayContaining(["BuildCookRun", "-map=/Game/Creston/Scenes/x/L_x", "-archive", "-archivedirectory=/w/archive", "-clientconfig=Shipping"]));
  });

  it("copies the template without build caches, leaving the original untouched", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "ue5-"));
    const tpl = path.join(root, "tpl");
    mkdirSync(path.join(tpl, "Config"), { recursive: true });
    mkdirSync(path.join(tpl, "Saved", "Logs"), { recursive: true });
    mkdirSync(path.join(tpl, "Intermediate"), { recursive: true });
    writeFileSync(path.join(tpl, "CrestonTemplate.uproject"), "{}");
    writeFileSync(path.join(tpl, "Config", "DefaultEngine.ini"), "x");
    writeFileSync(path.join(tpl, "Saved", "Logs", "a.log"), "x");
    const copy = await copyTemplate(path.join(tpl, "CrestonTemplate.uproject"), path.join(root, "job"));
    expect(copy).toBe(path.join(root, "job", "project", "CrestonTemplate.uproject"));
    expect(existsSync(path.join(root, "job", "project", "Config", "DefaultEngine.ini"))).toBe(true);
    expect(existsSync(path.join(root, "job", "project", "Saved"))).toBe(false);
    expect(existsSync(path.join(root, "job", "project", "Intermediate"))).toBe(false);
    expect(existsSync(path.join(tpl, "Saved", "Logs", "a.log"))).toBe(true);
  });
});

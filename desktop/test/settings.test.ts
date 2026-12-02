import { describe, expect, it } from "vitest";
import { defaultSettings, looksLikeSecretKey, validateSettings } from "../src/main/settings";
import { compareVersions, sameVersion } from "../src/shared/semver";
import { evaluateUpdate } from "../src/main/updateCheck";

const jwt = (payload: object) =>
  ["e30", Buffer.from(JSON.stringify(payload)).toString("base64url"), "sig"].join(".");

describe("settings never hold a service-role key", () => {
  it("refuses secret and service_role keys", () => {
    expect(looksLikeSecretKey("sb_secret_abc")).toBe(true);
    expect(looksLikeSecretKey(jwt({ role: "service_role" }))).toBe(true);
    expect(looksLikeSecretKey(jwt({ role: "anon" }))).toBe(false);
    expect(looksLikeSecretKey("sb_publishable_abc")).toBe(false);
    const s = { ...defaultSettings("/home/x"), supabasePublishableKey: "sb_secret_zzz" };
    expect(validateSettings(s).join(" ")).toMatch(/publishable key/);
  });

  it("requires exact renderer pins", () => {
    const s = defaultSettings("/home/x");
    expect(validateSettings(s)).toEqual([]);
    expect(validateSettings({ ...s, blender: { ...s.blender, version: "4.2" } }).join(" ")).toMatch(/exact version/);
  });
});

describe("versions", () => {
  it("compares and pins exactly", () => {
    expect(compareVersions("0.1.0", "0.2.0")).toBe(-1);
    expect(sameVersion("Blender 4.2.0", "4.2.0")).toBe(true);
    expect(sameVersion("4.2.1", "4.2.0")).toBe(false);
  });

  it("forces a minimum app version", () => {
    expect(evaluateUpdate("0.1.0", { minimumVersion: "0.2.0" }).blocked).toBe(true);
    expect(evaluateUpdate("0.2.0", { minimumVersion: "0.2.0", latestVersion: "0.3.0" }).message).toMatch(/0.3.0/);
    expect(evaluateUpdate("0.1.0", null).blocked).toBe(false);
  });
});

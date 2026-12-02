import { compareVersions } from "../shared/semver";

/**
 * Forced minimum version. The website publishes the minimum desktop version it
 * accepts (DESKTOP_MIN_VERSION); an older app refuses to claim jobs and shows
 * the download link. A failed check does not block (offline use is allowed),
 * but a known-too-old version always does.
 */
export interface UpdateStatus {
  current: string;
  minimum: string | null;
  latest: string | null;
  blocked: boolean;
  downloadUrl: string | null;
  message: string;
}

export function evaluateUpdate(
  current: string,
  policy: { minimumVersion?: string; latestVersion?: string; downloadUrl?: string } | null,
): UpdateStatus {
  if (!policy?.minimumVersion) {
    return { current, minimum: null, latest: null, blocked: false, downloadUrl: null, message: "Version policy unavailable." };
  }
  const blocked = compareVersions(current, policy.minimumVersion) < 0;
  const latest = policy.latestVersion ?? null;
  const newer = latest ? compareVersions(current, latest) < 0 : false;
  return {
    current,
    minimum: policy.minimumVersion,
    latest,
    blocked,
    downloadUrl: policy.downloadUrl ?? null,
    message: blocked
      ? `This app is ${current}; ${policy.minimumVersion} or newer is required. Install the update to build.`
      : newer
        ? `Update ${latest} is available.`
        : "Up to date.",
  };
}

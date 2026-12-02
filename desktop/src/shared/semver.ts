/** Exact-version helpers. Renderer pins are exact; app updates use ordering. */
export function parseVersion(text: string): [number, number, number] | null {
  const m = /(\d+)\.(\d+)(?:\.(\d+))?/.exec(text);
  if (!m) return null;
  return [Number(m[1]), Number(m[2]), Number(m[3] ?? 0)];
}

export function compareVersions(a: string, b: string): number {
  const pa = parseVersion(a);
  const pb = parseVersion(b);
  if (!pa || !pb) throw new Error(`Not a version: ${!pa ? a : b}`);
  for (let i = 0; i < 3; i++) {
    if (pa[i] !== pb[i]) return pa[i] < pb[i] ? -1 : 1;
  }
  return 0;
}

export function sameVersion(installed: string, pinned: string): boolean {
  const a = parseVersion(installed);
  const b = parseVersion(pinned);
  return !!a && !!b && a[0] === b[0] && a[1] === b[1] && a[2] === b[2];
}

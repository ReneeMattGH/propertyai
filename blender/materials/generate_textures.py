"""Procedural, tileable PBR textures for every material in manifest.json.

Writes textures/{id}/albedo.png (sRGB), roughness.png, normal.png (OpenGL +Y)
and ao.png (linear) for each material. Pure numpy plus zlib, so it runs in
Blender's bundled Python, in the engine venv, or anywhere else, and the output
is identical everywhere (seeded per material id). The library is licence-free
because nothing is downloaded.

    python generate_textures.py [--size 1024] [--only id1,id2] [--out DIR]

Rules enforced here (and re-checked by the quality gate):
  * albedo stays within [0.02, 0.90] linear on every channel (no pure black or white)
  * every map is seamless: all noise is periodic in the texture square
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import time
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.json"
ALBEDO_MIN, ALBEDO_MAX = 0.02, 0.90


# --------------------------------------------------------------------------- io
def write_png(path: Path, data: np.ndarray) -> None:
    """8-bit PNG (gray or RGB) without PIL."""
    arr = np.clip(np.round(data * 255.0), 0, 255).astype(np.uint8)
    if arr.ndim == 2:
        colour_type, channels = 0, 1
    else:
        colour_type, channels = 2, arr.shape[2]
        assert channels == 3
    h, w = arr.shape[:2]
    raw = b"".join(b"\x00" + arr[y].tobytes() for y in range(h))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, colour_type, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 6))
    png += chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(png)
    tmp.replace(path)


def read_png_gray_mean(path: Path) -> float:
    """Mean of an 8-bit PNG written by write_png (used by tests/gate)."""
    data = path.read_bytes()
    pos, idat, w, h, ct = 8, b"", 0, 0, 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            w, h, _, ct = struct.unpack(">IIBB", body[:10])
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    ch = 1 if ct == 0 else 3
    raw = zlib.decompress(idat)
    rows = np.frombuffer(raw, dtype=np.uint8).reshape(h, 1 + w * ch)[:, 1:]
    return float(rows.mean() / 255.0)


def linear_to_srgb(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


# ---------------------------------------------------------------------- noise
class Gen:
    def __init__(self, seed_text: str, size: int):
        seed = int.from_bytes(hashlib.sha256(seed_text.encode()).digest()[:8], "little")
        self.rng = np.random.default_rng(seed)
        self.n = size
        f = np.fft.fftfreq(size) * size
        self.fx, self.fy = np.meshgrid(f, f)
        self.fr = np.sqrt(self.fx ** 2 + self.fy ** 2)
        yy, xx = np.mgrid[0:size, 0:size]
        self.u = xx / size
        self.v = yy / size

    def fbm(self, beta: float = 2.0, low: float = 1.0, high: float | None = None, stretch: tuple[float, float] = (1, 1)) -> np.ndarray:
        """Periodic 1/f^beta noise normalised to 0..1. stretch>1 elongates along that axis."""
        white = self.rng.standard_normal((self.n, self.n))
        fx = self.fx * stretch[0]
        fy = self.fy * stretch[1]
        fr = np.sqrt(fx ** 2 + fy ** 2)
        amp = np.where(fr < low, 0.0, 1.0 / np.maximum(fr, 1e-6) ** (beta / 2))
        if high:
            amp *= np.exp(-((fr / high) ** 2))
        out = np.real(np.fft.ifft2(np.fft.fft2(white) * amp))
        out -= out.min()
        return out / max(out.max(), 1e-9)

    def blur(self, img: np.ndarray, radius_px: float) -> np.ndarray:
        g = np.exp(-(self.fr ** 2) * (radius_px / self.n * np.pi) ** 2 * 2)
        return np.real(np.fft.ifft2(np.fft.fft2(img) * g))


# ------------------------------------------------------------------ patterns
def pattern_maps(g: Gen, pattern: str, params: dict, tile_m: float):
    """Returns (height 0..1, albedo multiplier HxW or HxWx3, roughness offset)."""
    n = g.n
    one = np.ones((n, n))
    if pattern == "plaster":
        h = 0.6 * g.fbm(2.2, 2) + 0.4 * g.fbm(1.6, 16)
        return h, 1 + 0.035 * (g.fbm(2.0, 1) - 0.5), 0.06 * (h - 0.5)
    if pattern == "paint":
        h = g.fbm(1.2, 40, high=n / 6)
        return h, 1 + 0.015 * (g.fbm(2.5, 1) - 0.5), 0.04 * (h - 0.5)
    if pattern in ("none",):
        h = g.fbm(1.0, 60, high=n / 4) * 0.2
        return h, 1 + 0.006 * (g.fbm(2.0, 1) - 0.5), 0.0 * h
    if pattern == "noise":
        h = 0.5 * g.fbm(2.0, 2) + 0.5 * g.fbm(1.4, 24)
        return h, 1 + 0.06 * (h - 0.5), 0.08 * (h - 0.5)
    if pattern == "concrete":
        h = 0.7 * g.fbm(2.4, 1) + 0.3 * g.fbm(1.2, 30)
        pores = (g.fbm(1.0, 80) > 0.82).astype(float)
        h = h - 0.35 * pores
        return h, 1 + 0.12 * (g.fbm(2.2, 1) - 0.5) - 0.08 * pores, 0.1 * (g.fbm(2, 2) - 0.5)
    if pattern == "speckle":
        dots = (g.fbm(0.8, 90) > 0.8).astype(float)
        greys = (g.fbm(0.8, 60) > 0.78).astype(float)
        alb = 1 - 0.25 * dots - 0.1 * greys + 0.02 * (g.fbm(2, 1) - 0.5)
        return 0.1 * dots, alb, 0.0 * one
    if pattern == "marble":
        turb = g.fbm(2.0, 1)
        veins = np.abs(np.sin((g.u * 2 + g.v * 3 + 3.0 * turb) * np.pi * 2))
        veins = np.power(1 - veins, 12)
        fine = np.power(1 - np.abs(np.sin((g.u * 5 - g.v * 4 + 4 * g.fbm(2.0, 2)) * np.pi * 2)), 30)
        alb = 1 - 0.35 * veins - 0.15 * fine + 0.03 * (g.fbm(2, 2) - 0.5)
        return 0.05 * g.fbm(2, 4), alb, 0.0 * one
    if pattern == "tiles":
        tile = float(params.get("tile_m", tile_m))
        grout = float(params.get("grout_m", 0.003))
        per = max(1, round(tile_m / tile))
        cell = (g.u * per) % 1.0, (g.v * per) % 1.0
        gw = grout / tile
        edge = np.minimum(np.minimum(cell[0], 1 - cell[0]), np.minimum(cell[1], 1 - cell[1]))
        in_grout = edge < gw / 2
        bevel = np.clip(edge / (gw * 1.5 + 1e-6), 0, 1)
        idx = (np.floor(g.u * per) + 7 * np.floor(g.v * per)).astype(int)
        tone = (np.sin(idx * 12.9898) * 43758.5453) % 1.0
        alb = (1 + 0.05 * (tone - 0.5) + 0.02 * (g.fbm(2, 3) - 0.5)) * np.where(in_grout, 0.8, 1.0)
        h = np.where(in_grout, 0.0, 0.6 + 0.4 * bevel) + 0.02 * g.fbm(1.5, 20)
        rough = np.where(in_grout, 0.35, 0.0)
        return h, alb, rough
    if pattern == "planks":
        pw = float(params.get("plank_width_m", 0.19)) / tile_m
        pl = float(params.get("plank_length_m", 1.8)) / tile_m
        rows = max(1, round(1 / pw))
        pw = 1 / rows
        row = np.floor(g.v / pw)
        offset = ((row * 0.618) % 1.0) * pl
        plank_u = (g.u + offset) / pl
        plank_idx = np.floor(plank_u) + row * 31
        within_u = plank_u % 1.0
        within_v = (g.v / pw) % 1.0
        seam = np.minimum(np.minimum(within_v, 1 - within_v) * pw * tile_m, np.minimum(within_u, 1 - within_u) * pl * tile_m)
        groove = np.clip(seam / 0.0015, 0, 1)
        tone = (np.sin(plank_idx * 78.233) * 43758.5453) % 1.0
        grain = g.fbm(2.0, 1, stretch=(0.08, 1.0))
        rings = 0.5 + 0.5 * np.sin((g.v * rows * 6 + 4 * grain) * np.pi * 2)
        alb = 1 + 0.16 * (tone - 0.5) + 0.12 * (grain - 0.5) - 0.06 * rings
        alb = alb * (0.85 + 0.15 * groove)
        h = 0.3 + 0.6 * groove + 0.1 * grain
        return h, alb, 0.08 * (rings - 0.5)
    if pattern == "grain":
        grain = g.fbm(2.0, 1, stretch=(0.06, 1.0))
        rings = 0.5 + 0.5 * np.sin((g.v * 18 + 5 * grain) * np.pi * 2)
        return 0.3 * grain + 0.1 * rings, 1 + 0.18 * (grain - 0.5) - 0.08 * rings, 0.06 * (rings - 0.5)
    if pattern == "brushed":
        streaks = g.fbm(1.6, 2, stretch=(0.02, 1.0))
        return 0.2 * streaks, 1 + 0.05 * (streaks - 0.5), 0.12 * (streaks - 0.5)
    if pattern == "weave":
        k = 120
        warp = 0.5 + 0.5 * np.sin(g.u * k * np.pi * 2)
        weft = 0.5 + 0.5 * np.sin(g.v * k * np.pi * 2)
        checker = (np.floor(g.u * k) + np.floor(g.v * k)) % 2
        h = np.where(checker > 0, warp, weft) * 0.8 + 0.2 * g.fbm(1.5, 10)
        return h, 1 + 0.1 * (h - 0.5) + 0.04 * (g.fbm(2, 2) - 0.5), 0.05 * (h - 0.5)
    if pattern == "boucle":
        loops = g.fbm(0.6, 70, high=n / 5)
        loops = np.power(loops, 0.7)
        return loops, 1 + 0.14 * (loops - 0.5), 0.05 * (loops - 0.5)
    if pattern == "leather":
        cells = g.fbm(1.0, 50, high=n / 6)
        creases = np.power(np.abs(cells - 0.5) * 2, 0.4)
        return creases, 1 + 0.1 * (creases - 0.5) + 0.08 * (g.fbm(2, 1) - 0.5), 0.1 * (creases - 0.5)
    raise ValueError(f"Unknown pattern {pattern}")


def normal_from_height(g: Gen, h: np.ndarray, strength: float) -> np.ndarray:
    dx = (np.roll(h, -1, axis=1) - np.roll(h, 1, axis=1)) * 0.5
    dy = (np.roll(h, -1, axis=0) - np.roll(h, 1, axis=0)) * 0.5
    k = strength * g.n / 64.0
    nx, ny = -dx * k, dy * k  # OpenGL convention: +Y up in the image
    nz = np.ones_like(h)
    length = np.sqrt(nx ** 2 + ny ** 2 + nz ** 2)
    return np.stack([nx / length, ny / length, nz / length], axis=-1) * 0.5 + 0.5


def ao_from_height(g: Gen, h: np.ndarray) -> np.ndarray:
    cavity = g.blur(h, 6) - h
    return np.clip(1.0 - np.maximum(cavity, 0) * 2.5, 0.55, 1.0)


def generate(material: dict, out_dir: Path, size: int) -> dict:
    g = Gen(material["id"], size)
    h, alb_mul, rough_off = pattern_maps(g, material["pattern"], material.get("params") or {}, float(material.get("tile_m", 1.0)))
    base = np.array(material["albedo_linear"], dtype=float)
    if alb_mul.ndim == 2:
        alb_mul = alb_mul[..., None]
    albedo = np.clip(base[None, None, :] * alb_mul, ALBEDO_MIN, ALBEDO_MAX)
    rough = np.clip(float(material["roughness"]) + rough_off, 0.02, 1.0)
    normal = normal_from_height(g, h, float(material.get("normal_strength", 0.5)))
    ao = ao_from_height(g, h)
    target = out_dir / material["id"]
    write_png(target / "albedo.png", linear_to_srgb(albedo))
    write_png(target / "roughness.png", rough)
    write_png(target / "normal.png", normal)
    write_png(target / "ao.png", ao)
    return {
        "id": material["id"],
        "albedo_min": float(albedo.min()),
        "albedo_max": float(albedo.max()),
        "size": size,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--size", type=int, default=0, help="override texture_size from the manifest")
    ap.add_argument("--only", default="", help="comma-separated material ids")
    ap.add_argument("--out", default=str(HERE))
    args = ap.parse_args(argv)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    only = {x for x in args.only.split(",") if x}
    out_root = Path(args.out)
    report = []
    started = time.time()
    for material in manifest["materials"]:
        if only and material["id"] not in only:
            continue
        size = args.size or int(material.get("texture_size", 1024))
        report.append(generate(material, out_root / "textures", size))
    (out_root / "textures" / "generated.json").write_text(
        json.dumps({"pack": manifest["pack"], "materials": report, "seconds": round(time.time() - started, 1)}, indent=2)
    )
    print(f"generated {len(report)} materials in {time.time() - started:.1f}s -> {out_root / 'textures'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else None))

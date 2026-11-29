"""Turn a cut-out concept into an opaque, edge-bled texture for a game mesh.

The concept generators crop objects onto transparency. A front-planar UV map
samples the whole texture rectangle, including those transparent margins, so a
raw RGBA cut-out can produce black or dirty fringes on the mesh. This CPU pass:

  * trims to the object's alpha bounds (no dead margin);
  * floods the transparent RGB from adjacent object pixels (alpha bleed);
  * makes the result fully opaque, preserving the painted silhouette;
  * optionally squares the canvas with edge-clamped padding;
  * resizes to a 512 px budget by default;
  * writes hashes and exact geometry for provenance.

    python bin/prepare_concept_texture.py concept-hi.png texture.png \
      --max-px 512 --pad 0 --report texture.json

It is intentionally just material preparation: the artwork is the generated
concept, and the previously established front-planar UV contract does not
change. Use this immediately before `prepare_game_mesh.py`.
"""
import argparse
import hashlib
import json
import os
from collections import deque

from PIL import Image


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def drop_bottom_islands(alpha, min_ratio=0.78, max_area=0.25):
    """Remove detached floor-shadow blobs from a cut-out concept.

    MOSS often adds a soft studio shadow below generated objects, and the
    background flood fill keeps it when it is not background-coloured. If it
    is detached, it survives to the texture and stretches the front-planar UV
    bounds. Keep every island that starts in the upper part of the canvas and
    only drop small islands whose top is in the bottom band.
    """
    import numpy as np

    a = np.asarray(alpha)
    on = a > 96
    h, w = on.shape
    seen = np.zeros_like(on, dtype=bool)
    comps = []
    for y0, x0 in zip(*np.nonzero(on)):
        if seen[y0, x0]:
            continue
        q = deque([(y0, x0)])
        seen[y0, x0] = True
        pixels = []
        while q:
            y, x = q.popleft()
            pixels.append((y, x))
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < h and 0 <= nx < w and on[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    q.append((ny, nx))
        ys, xs = zip(*pixels)
        comps.append({'area': len(pixels), 'top': min(ys), 'pixels': pixels})
    if not comps:
        return alpha
    largest = max(c['area'] for c in comps)
    drop = set()
    for c in comps:
        if c['area'] == largest:
            continue
        if c['top'] / h >= min_ratio and c['area'] <= largest * max_area:
            drop.update(c['pixels'])
    if not drop:
        return alpha
    out = a.copy()
    for y, x in drop:
        out[y, x] = 0
    return Image.fromarray(out, 'L')


def drop_bottom_shadow_key(image):
    """Remove the violet floor shadow MOSS adds to a round concept.

    The shadow is attached to the alpha silhouette, so a component trim cannot
    remove it. It is chromatically distinct from the cobalt/brass/pink object:
    in the lower band it is violet with B well above R and G. Restrict the key
    to the bottom fifth and only remove violet-dominant pixels; object paint is
    never selected by that combination.
    """
    import numpy as np

    rgba = np.asarray(image).copy()
    h = rgba.shape[0]
    r, g, b = (rgba[..., i].astype(np.int16) for i in range(3))
    band = np.zeros((h, rgba.shape[1]), dtype=bool)
    band[int(h * 0.78):, :] = True
    shadow = band & (r > 70) & (r < 190) & (b > 150) & ((b - g) > 45) & ((b - r) > 45)
    rgba[shadow, 3] = 0
    return Image.fromarray(rgba, 'RGBA')


def alpha_bleed(rgb, alpha, passes=64):
    """Fill transparent RGB from opaque neighbours, leaving alpha untouched.

    This is nearest-colour diffusion, not painting: it prevents bilinear
    filtering at the silhouette from mixing in black, which is what a raw
    transparent PNG does in a front-planar texture.
    """
    import numpy as np

    rgb = np.asarray(rgb, dtype=np.float32).copy()
    opaque = np.asarray(alpha) > 200
    if not opaque.any():
        raise SystemExit('concept texture is fully transparent')
    if opaque.all():
        return Image.fromarray(rgb.clip(0, 255).astype(np.uint8), 'RGB')
    for _ in range(passes):
        if opaque.all():
            break
        acc = np.zeros_like(rgb)
        count = np.zeros(opaque.shape, dtype=np.float32)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            src_y = slice(max(0, dy), rgb.shape[0] + min(0, dy))
            dst_y = slice(max(0, -dy), rgb.shape[0] + min(0, -dy))
            src_x = slice(max(0, dx), rgb.shape[1] + min(0, dx))
            dst_x = slice(max(0, -dx), rgb.shape[1] + min(0, -dx))
            valid = opaque[src_y, src_x]
            acc[dst_y, dst_x] += rgb[src_y, src_x] * valid[..., None]
            count[dst_y, dst_x] += valid
        fill = ~opaque & (count > 0)
        if not fill.any():
            break
        rgb[fill] = acc[fill] / count[fill, None]
        opaque[fill] = True
    # Any unreachable holes get the mean opaque colour; this only affects
    # enclosed transparent pockets, never the visible silhouette.
    if not opaque.all():
        mean = rgb[opaque].mean(axis=0)
        rgb[~opaque] = mean
    return Image.fromarray(rgb.clip(0, 255).astype(np.uint8), 'RGB')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('source')
    ap.add_argument('output')
    ap.add_argument('--max-px', type=int, default=512)
    ap.add_argument('--pad', type=float, default=0.0,
                    help='fraction of the longest side added as edge-clamped margin')
    ap.add_argument('--drop-bottom-islands', action='store_true',
                    help='remove detached studio shadows at the bottom of the cut-out')
    ap.add_argument('--drop-shadow', action='store_true',
                    help='remove a violet attached studio shadow in the bottom band')
    ap.add_argument('--report')
    args = ap.parse_args()

    src = Image.open(args.source).convert('RGBA')
    if args.drop_shadow:
        src = drop_bottom_shadow_key(src)
    alpha = src.getchannel('A')
    if args.drop_bottom_islands:
        alpha = drop_bottom_islands(alpha)
        src.putalpha(alpha)
    bbox = alpha.point(lambda v: 255 if v > 96 else 0).getbbox()
    if not bbox:
        raise SystemExit('concept texture is empty')
    cropped = src.crop(bbox)
    rgb = cropped.convert('RGB')
    alpha = cropped.getchannel('A')
    opaque = alpha_bleed(rgb, alpha)

    if args.pad > 0:
        w, h = opaque.size
        margin = round(max(w, h) * args.pad)
        # Solid edge-colour margin, not black: front-planar UVs may sample it.
        edge = opaque.crop((0, 0, w, 1)).resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
        padded = Image.new('RGB', (w + margin * 2, h + margin * 2), edge)
        padded.paste(opaque, (margin, margin))
        opaque = padded

    if args.max_px and max(opaque.size) != args.max_px:
        k = args.max_px / max(opaque.size)
        opaque = opaque.resize((max(1, round(opaque.width * k)), max(1, round(opaque.height * k))),
                               Image.Resampling.LANCZOS)
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    opaque.save(args.output, optimize=True)

    report = {
        'source': os.path.abspath(args.source),
        'source_sha256': sha256(args.source),
        'output': os.path.abspath(args.output),
        'output_sha256': sha256(args.output),
        'source_bbox': list(bbox),
        'source_size': list(src.size),
        'size': list(opaque.size),
        'opaque': True,
        'alpha_threshold': 96,
        'bleed_source_threshold': 200,
        'alpha_bleed_passes': 64,
        'pad': args.pad,
        'drop_bottom_islands': args.drop_bottom_islands,
        'drop_shadow': args.drop_shadow,
    }
    print('TEXTURE', json.dumps(report))
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, 'w', encoding='utf-8') as fh:
            json.dump(report, fh, indent=2)


if __name__ == '__main__':
    main()

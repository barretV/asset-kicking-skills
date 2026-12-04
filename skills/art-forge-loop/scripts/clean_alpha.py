"""Make a cutout cleanly transparent: no leftover background specks, tinted rims, drop shadows or haze.

    python clean_alpha.py in.png [more.png ...] [--out DIR] [--key '#d0c8d8'] [--matte auto|comfy|none] [--check]

Works on a raw image painted on a flat background or on an existing RGBA cutout. Each file goes through:

1. matte     colour cutout from the border (raw images), intersected with an AI foreground matte when one is
             available (BiRefNet through ComfyUI's built-in RemoveBackground node). The matte only ever removes
             whole pixels, never softens the cutout's edge, and never removes dark ink next to the shape: it takes
             out drop shadows and pockets painted in a darker shade of the background.
2. haze      alpha below 24 becomes 0 (faint smears and ghost streaks).
3. specks    detached islands smaller than 0.4% of the largest piece, or never more than half opaque, are dropped.
4. rims      edge pixels (within 2 px of transparency) that look like the background colour take the colour
             of the nearest solid pixel inside, so no pink, white or lavender fringe is left.
5. check     counts what is left: background-coloured pixels on the rim, islands, haze. A clean file reports 0/0/0.

--check only reports (exit 1 if any file is not clean). Without --out, files are cleaned in place.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

import numpy as np
from PIL import Image, ImageFilter

SERVER = os.environ.get('COMFY_SERVER', 'http://127.0.0.1:8188')
MATTE_MODEL = os.environ.get('FORGE_MATTE_MODEL', 'birefnet.safetensors')
HAZE = 24
SPECK = 0.004
RIM = 2
FORGE_BG = (208, 200, 216)  # the flat lavender forge_loop asks MOSS to paint on
KEY_DIST = 60   # a rim pixel this close to the key colour is fringe


# ---------- small image helpers (numpy only, no scipy needed) ----------

def label(mask):
    """Connected components (8-neighbour). Returns (labels, sizes) with sizes[0] unused."""
    try:
        from scipy import ndimage
        lab, n = ndimage.label(mask, structure=np.ones((3, 3), int))
        return lab, np.bincount(lab.ravel(), minlength=n + 1)
    except ImportError:
        pass
    h, w = mask.shape
    lab = np.zeros((h, w), np.int32)
    n = 0
    for y0, x0 in zip(*np.nonzero(mask)):
        if lab[y0, x0]:
            continue
        n += 1
        stack = [(y0, x0)]
        lab[y0, x0] = n
        while stack:
            y, x = stack.pop()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not lab[ny, nx]:
                        lab[ny, nx] = n
                        stack.append((ny, nx))
    return lab, np.bincount(lab.ravel(), minlength=n + 1)


def erode(mask, r):
    img = Image.fromarray((mask * 255).astype(np.uint8))
    for _ in range(r):
        img = img.filter(ImageFilter.MinFilter(3))
    return np.asarray(img) > 127


def key_color(rgba):
    """The background colour: the median of the border on a raw image, else of the pixels just outside the cutout."""
    a = rgba[..., 3]
    rgb = rgba[..., :3].astype(int)
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    if (a == 255).all():
        return np.median(border, axis=0)
    # an existing cutout no longer shows its background: assume the forge's flat lavender unless --key says otherwise
    return np.array(FORGE_BG, float)


# ---------- the AI matte ----------

def _req(path, data=None, headers=None, timeout=60):
    req = urllib.request.Request(SERVER + path, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def comfy_matte(img):
    """Foreground mask (L) from BiRefNet via ComfyUI, or None if the server or the model is not there."""
    import io
    import time
    try:
        # the option list's shape differs between ComfyUI versions; the model name appearing is what matters
        if json.dumps(MATTE_MODEL) not in _req('/object_info/LoadBackgroundRemovalModel', timeout=5).decode():
            return None
    except Exception:
        return None
    buf = io.BytesIO()
    img.convert('RGB').save(buf, 'PNG')
    name = f'matte-{uuid.uuid4().hex[:8]}.png'
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
            'Content-Type: image/png\r\n\r\n').encode() + buf.getvalue() + \
           f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n--{boundary}--\r\n'.encode()
    up = json.loads(_req('/upload/image', body, {'Content-Type': f'multipart/form-data; boundary={boundary}'}))
    g = {
        '1': {'class_type': 'LoadImage', 'inputs': {'image': up['name']}},
        '2': {'class_type': 'LoadBackgroundRemovalModel', 'inputs': {'bg_removal_name': MATTE_MODEL}},
        '3': {'class_type': 'RemoveBackground', 'inputs': {'bg_removal_model': ['2', 0], 'image': ['1', 0]}},
        '4': {'class_type': 'MaskToImage', 'inputs': {'mask': ['3', 0]}},
        '5': {'class_type': 'SaveImage', 'inputs': {'images': ['4', 0], 'filename_prefix': 'forge-matte'}},
    }
    pid = json.loads(_req('/prompt', json.dumps({'prompt': g, 'client_id': uuid.uuid4().hex}).encode(),
                          {'Content-Type': 'application/json'}))['prompt_id']
    for _ in range(300):
        time.sleep(0.5)
        hist = json.loads(_req('/history/' + pid))
        if pid in hist:
            outs = hist[pid].get('outputs', {}).get('5', {}).get('images', [])
            if not outs:
                return None
            o = outs[0]
            q = urllib.parse.urlencode({'filename': o['filename'], 'subfolder': o.get('subfolder', ''), 'type': o.get('type', 'output')})
            m = Image.open(io.BytesIO(_req('/view?' + q))).convert('L')
            return m.resize(img.size, Image.LANCZOS) if m.size != img.size else m
    return None


def rembg_matte(img):
    try:
        from rembg import new_session, remove
    except Exception:
        return None
    return remove(img.convert('RGB'), session=new_session('isnet-anime'), only_mask=True).convert('L')


def ai_matte(img, how='auto'):
    if how == 'none':
        return None, 'none'
    if how in ('auto', 'comfy'):
        m = comfy_matte(img)
        if m is not None:
            return m, 'birefnet'
        if how == 'comfy':
            raise SystemExit(f'no BiRefNet matte from ComfyUI at {SERVER} (model {MATTE_MODEL})')
    m = rembg_matte(img)
    return (m, 'isnet-anime') if m is not None else (None, 'none')


# ---------- the passes ----------

def colour_cutout(rgba, key, tol=38):
    """Flood the flat background in from the border (raw images only)."""
    from collections import deque
    rgb = rgba[..., :3].astype(int)
    h, w = rgb.shape[:2]
    close = np.sqrt(((rgb - key) ** 2).sum(-1)) < tol
    bg = np.zeros((h, w), bool)
    q = deque([(y, x) for y in range(h) for x in (0, w - 1)] + [(y, x) for x in range(w) for y in (0, h - 1)])
    while q:
        y, x = q.popleft()
        if 0 <= y < h and 0 <= x < w and close[y, x] and not bg[y, x]:
            bg[y, x] = True
            q.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))
    return np.where(bg, 0, 255).astype(np.uint8)


def dilate(mask, r):
    img = Image.fromarray((mask * 255).astype(np.uint8))
    for _ in range(r):
        img = img.filter(ImageFilter.MaxFilter(3))
    return np.asarray(img) > 127


def matte_removal(rgb, fg, matte, guard=0.6, band=4, dark=80):
    """Pixels the AI matte says are background, as a bool mask (None if the matte is unusable).

    The matte only removes, and only whole pixels: the cutout keeps its own hard alpha, so lines stay crisp.
    A matte edge tends to sit a pixel or two inside an ink outline, so dark pixels within `band` px of the
    matte's foreground are never removed: the outline survives while a pale or tinted shadow next to it goes.
    If the matte would remove 40% or more of the shape, it misread the image and is ignored."""
    if matte is None or not fg.any():
        return None
    keep = np.asarray(matte) >= 128
    if (keep & fg).sum() / fg.sum() < guard:
        return None
    ink = rgb.max(-1) < dark
    return fg & ~keep & ~(ink & dilate(keep, band))


def apply_matte(rgba, matte, guard=0.6):
    alpha = rgba[..., 3]
    remove = matte_removal(rgba[..., :3].astype(int), alpha > 127, matte, guard)
    if remove is None:
        return alpha, False
    alpha = alpha.copy()
    alpha[remove] = 0
    return alpha, True


def drop_haze_and_specks(alpha):
    alpha = alpha.copy()
    alpha[alpha < HAZE] = 0
    lab, sizes = label(alpha > 0)
    if len(sizes) <= 1:
        return alpha
    big = sizes[1:].max()
    peak = np.zeros(len(sizes), np.int32)
    np.maximum.at(peak, lab.ravel(), alpha.ravel())
    drop = (sizes < SPECK * big) | (peak < 128)
    drop[0] = False
    alpha[drop[lab]] = 0
    return alpha


def fix_rims(rgba, key):
    """Rim pixels that lean toward the key colour take the colour of the nearest solid inside pixel."""
    out = rgba.copy()
    a = out[..., 3]
    on = a > 0
    core = erode(a == 255, RIM)
    rim = on & ~core
    if key is None or not rim.any() or not core.any():
        return out
    rgb = out[..., :3].astype(np.float32)
    d_key = np.sqrt(((rgb - key) ** 2).sum(-1))
    bad = rim & (d_key < KEY_DIST)   # only pixels that look like the background; ink and art stay as they are
    # spread core colours outward a few rings: each ring takes the mean of its solid neighbours
    filled = core.copy()
    col = np.where(core[..., None], rgb, 0)
    for _ in range(RIM + 5):
        acc = np.zeros_like(col)
        cnt = np.zeros(core.shape, np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy or dx:
                    sf = np.roll(np.roll(filled, dy, 0), dx, 1)
                    acc += np.roll(np.roll(col, dy, 0), dx, 1) * sf[..., None]
                    cnt += sf
        grow = ~filled & (cnt > 0)
        col[grow] = acc[grow] / cnt[grow][:, None]
        filled |= grow
    take = bad & filled
    out[..., :3][take] = np.clip(col[take], 0, 255).astype(np.uint8)
    out[..., 3][bad & ~filled] = 0   # background-coloured with nothing solid nearby: it was never art
    return out


def soften_edge(rgba, key, radius=0.7):
    """A hard cut looks jagged: feather the alpha by under a pixel outward. The new partly transparent pixels
    still hold background colour, so fix_rims (run after this) paints them from the outline inside."""
    out = rgba.copy()
    hard = Image.fromarray(out[..., 3])
    soft = np.asarray(hard.filter(ImageFilter.GaussianBlur(radius)))
    out[..., 3] = np.maximum(out[..., 3], np.where(soft >= HAZE, soft, 0)).astype(np.uint8)
    return out


def report(rgba, key):
    a = rgba[..., 3]
    on = a > 0
    rim = on & ~erode(on, RIM)
    if key is not None:
        d = np.sqrt(((rgba[..., :3].astype(int) - key) ** 2).sum(-1))
        tinted = int((rim & (d < KEY_DIST * 0.6)).sum())
    else:
        tinted = 0
    lab, sizes = label(on)
    big = sizes[1:].max() if len(sizes) > 1 else 0
    islands = int(((sizes[1:] < SPECK * big)).sum()) if big else 0
    haze = int(((a > 0) & (a < HAZE)).sum())
    return {'key_rim_px': tinted, 'islands': islands, 'haze_px': haze,
            'clean': tinted == 0 and islands == 0 and haze == 0}


def clean(img, key=None, matte='auto', bg_tol=38):
    """Return (clean RGBA image, info dict)."""
    rgba = np.asarray(img.convert('RGBA')).copy()
    raw = (rgba[..., 3] == 255).all()
    k = np.array(key, float) if key is not None else key_color(rgba)
    if raw:
        rgba[..., 3] = colour_cutout(rgba, k, bg_tol)
    m, source = ai_matte(img, matte)
    rgba[..., 3], used = apply_matte(rgba, m)
    rgba[..., 3] = drop_haze_and_specks(rgba[..., 3])
    if raw:
        rgba = soften_edge(rgba, k)
    rgba = fix_rims(rgba, k)
    rgba[..., :3][rgba[..., 3] == 0] = 0
    info = report(rgba, k)
    info.update({'matte': source if used else 'none', 'key': None if k is None else [int(v) for v in k]})
    return Image.fromarray(rgba), info


def parse_key(s):
    s = s.lstrip('#')
    return [int(s[i:i + 2], 16) for i in (0, 2, 4)]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('files', nargs='+')
    p.add_argument('--out', default=None, help='output folder (default: clean in place)')
    p.add_argument('--key', default=None, help='background colour, #rrggbb (default: read from the image)')
    p.add_argument('--matte', choices=('auto', 'comfy', 'none'), default='auto')
    p.add_argument('--bg-tol', type=int, default=38)
    p.add_argument('--check', action='store_true', help='report only; exit 1 if any file is not clean')
    a = p.parse_args()
    key = parse_key(a.key) if a.key else None
    dirty = 0
    for f in a.files:
        img = Image.open(f)
        if a.check:
            arr = np.asarray(img.convert('RGBA'))
            info = report(arr, np.array(key, float) if key else key_color(arr))
        else:
            out, info = clean(img, key, a.matte, a.bg_tol)
            dst = os.path.join(a.out, os.path.basename(f)) if a.out else f
            if a.out:
                os.makedirs(a.out, exist_ok=True)
            out.save(dst)
        dirty += not info['clean']
        print(f"{'clean' if info['clean'] else 'DIRTY'}  {f}  " + json.dumps({k: v for k, v in info.items() if k != 'clean'}), flush=True)
    sys.exit(1 if a.check and dirty else 0)


if __name__ == '__main__':
    main()

"""Preservation-first style pass with MOSS-Image edit references.

    python <skill>/scripts/style_pass.py work/forge/<job> --guide game --seeds 2

Reads JOB_DIR/job.json. Each processed target needs an `init` (the shape and
silhouette to preserve) and may set `style_protect`: a list of boxes
[x0, y0, x1, y1] in 0..1 coordinates of the init's visible content (its alpha
bounding box). `style_protect_mode` picks how: `region` (default) grows each
box through the init's own flat plate colour and fills that whole plate with
one palette colour sampled from the generated image, so a label area stays
blank and matches the new art; `flat` fills only the box rectangle; `exact`
keeps the init's pixels (use it for logos, emblems and medallion centers).
A box can override the target mode with {"box": [...], "mode": "exact"}.
The alpha silhouette is always kept exactly.

Writes JOB_DIR/style/<target>/s<seed>.png (RGBA) and -preview.png. It never
edits picks.json or approvals.json and refuses to overwrite an existing output.
A job `style_palette` (or --palette) plus `palette_strength` deterministically
pulls opaque pixels toward shared anchors in Lab after the protected composite;
alpha and protected plates stay fixed. The output JSON records init/guide/prompt
SHA-256 so a repeat run can prove it used identical inputs.

This is reference-conditioned generation plus a deterministic protection
composite, not automatic style transfer or a consistency guarantee. It needs
the MOSS edit adapter `moss_image_edit_lora_rank_64_bf16.safetensors` in
ComfyUI's models/loras. Review every result.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SERVER = os.environ.get('COMFY_SERVER', 'http://127.0.0.1:8188')
ADAPTER = 'moss_image_edit_lora_rank_64_bf16.safetensors'
UNET = 'moss_image_sft_turbo_int8_convrot.safetensors'
CLIP = 'qwen3.5_9b_w4a8_gptq.safetensors'
VAE = 'flux2-vae_small.safetensors'
BG = (208, 200, 216)
STEPS = 30
CFG = 4.0


def request(path, data=None, headers=None, timeout=60):
    req = urllib.request.Request(SERVER + path, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def guide(cfg, name):
    guides = cfg.get('style_guides', {})
    if not isinstance(guides, dict) or name not in guides:
        raise ValueError(f'unknown style guide {name!r}')
    data = guides[name]
    if not isinstance(data, dict) or not isinstance(data.get('brief'), str) or not data['brief'].strip():
        raise ValueError(f'style guide {name!r} needs a nonempty brief')
    images = data.get('images')
    if not isinstance(images, list) or not 1 <= len(images) <= 4:
        raise ValueError(f'style guide {name!r} needs 1-4 reference images')
    for path in images:
        if not isinstance(path, str) or not os.path.isfile(path):
            raise ValueError(f'style guide {name!r}: missing reference {path!r}')
        try:
            with Image.open(path) as im:
                im.verify()
        except (OSError, ValueError) as exc:
            raise ValueError(f'style guide {name!r}: unreadable reference {path!r}: {exc}') from exc
    return {'name': name, 'brief': data['brief'].strip(), 'images': list(images)}


def check_adapter():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from moss.moss_generate import comfy_dir
        path = os.path.join(comfy_dir(), 'models', 'loras', ADAPTER)
    except Exception as exc:
        print(f'WARNING: could not verify the MOSS edit adapter: {exc}', file=sys.stderr)
        return
    if not os.path.isfile(path):
        raise SystemExit(f'MISSING {path}. Install the MOSS edit LoRA in ComfyUI models/loras first; see SKILL.md.')


def slug(key):
    return re.sub(r'[^A-Za-z0-9_.-]+', '__', key)


def prepare_init(path, size, fill=0.82):
    """Crop an RGBA init to its content, fit it on the style canvas, and return RGB, alpha and placement."""
    im = Image.open(path).convert('RGBA')
    bbox = im.getchannel('A').getbbox()
    if not bbox:
        raise ValueError(f'{path}: init has no opaque content')
    im = im.crop(bbox)
    k = fill * size / max(im.size)
    im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.Resampling.LANCZOS)
    ox, oy = (size - im.width) // 2, (size - im.height) // 2
    alpha = Image.new('L', (size, size), 0)
    alpha.paste(im.getchannel('A'), (ox, oy))
    rgb = Image.new('RGBA', (size, size), BG + (255,))
    rgb.alpha_composite(im, (ox, oy))
    return rgb.convert('RGB'), alpha, (ox, oy, im.width, im.height)


def protect_pixels(boxes, placement):
    ox, oy, w, h = placement
    for box in boxes:
        if not (isinstance(box, (list, tuple)) and len(box) == 4):
            raise ValueError(f'protect box must be [x0, y0, x1, y1], got {box!r}')
        x0, y0, x1, y1 = (float(v) for v in box)
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise ValueError(f'protect box out of range: {box!r}')
        yield (round(ox + x0 * w), round(oy + y0 * h), round(ox + x1 * w), round(oy + y1 * h))


def protected_mask(boxes, placement, size):
    mask = np.zeros((size, size), dtype=bool)
    for x0, y0, x1, y1 in protect_pixels(boxes, placement):
        mask[y0:y1, x0:x1] = True
    return mask


def region_mask(init_rgb, alpha, box, placement, tolerance=30):
    """Grow one protected plate from the init's own flat colour, stopping at the frame."""
    original = np.asarray(init_rgb.convert('RGB')).copy()
    arr = original.copy()
    a = np.asarray(alpha)
    opaque = a > 0
    bx0, by0, bx1, by1 = next(protect_pixels([box], placement))
    mask = np.zeros(a.shape, dtype=bool)
    if bx1 <= bx0 or by1 <= by0:
        return mask
    crop = arr[by0:by1, bx0:bx1]
    valid = opaque[by0:by1, bx0:bx1]
    if not valid.any():
        return mask
    med = np.median(crop[valid], axis=0)
    ys, xs = np.nonzero(valid)
    k = ((crop[ys, xs].astype(float) - med) ** 2).sum(1).argmin()
    sy, sx = int(ys[k]) + by0, int(xs[k]) + bx0
    candidates = [(255, 0, 255), (0, 255, 0), (255, 255, 0), (0, 255, 255), (255, 128, 0), (128, 0, 255)]
    distance = lambda c: sum((c[i] - med[i]) ** 2 for i in range(3))
    block = max(candidates, key=distance)
    sentinel = next((c for c in candidates if c != block and distance(c) > 90 ** 2
                     and not np.any(np.all(original == c, axis=-1))), (255, 0, 255))
    arr[~opaque] = block
    canvas = Image.fromarray(arr)
    ImageDraw.floodfill(canvas, (sx, sy), sentinel, thresh=tolerance)
    filled = np.asarray(canvas)
    mask = np.all(filled == sentinel, axis=-1) & opaque
    mask &= ~np.all(original == sentinel, axis=-1)
    return mask


def composite(subject_rgb, alpha, styled, boxes, placement, mode='region', tolerance=30):
    if mode not in ('region', 'flat', 'exact'):
        raise ValueError(f'protect mode must be region, flat or exact, got {mode!r}')
    base = np.asarray(subject_rgb.convert('RGB')).astype(float)
    s = np.asarray(styled.convert('RGB').resize(subject_rgb.size, Image.Resampling.LANCZOS)).astype(float)
    a = np.asarray(alpha).astype(float) / 255.0
    size = subject_rgb.width
    plates = []
    exact = np.zeros((size, size), dtype=bool)
    for item in boxes:
        box = item.get('box') if isinstance(item, dict) else item
        item_mode = item.get('mode', mode) if isinstance(item, dict) else mode
        if item_mode not in ('region', 'flat', 'exact'):
            raise ValueError(f'protect mode must be region, flat or exact, got {item_mode!r}')
        if item_mode == 'region':
            plates.append(region_mask(subject_rgb, alpha, box, placement, tolerance))
            continue
        mask = np.zeros((size, size), dtype=bool)
        x0, y0, x1, y1 = next(protect_pixels([box], placement))
        mask[y0:y1, x0:x1] = True
        if item_mode == 'exact':
            exact |= mask
        else:
            plates.append(mask)
    protect = exact.copy()
    for plate in plates:
        protect |= plate
    styled_bg = (s.mean(-1) > 165) & ((s.max(-1) - s.min(-1)) < 18)
    region = (a > 0) & ~protect & ~styled_bg
    m = np.asarray(Image.fromarray((region * 255).astype('uint8')).filter(ImageFilter.GaussianBlur(1.2))).astype(float) / 255.0
    m[protect] = 0.0
    m[a <= 0] = 0.0
    out_rgb = base * (1 - m[..., None]) + s * m[..., None]
    for plate in plates:
        if not plate.any():
            continue
        flat = np.median(s[plate], axis=0)
        bm = np.asarray(Image.fromarray((plate * 255).astype('uint8')).filter(ImageFilter.GaussianBlur(1.0))).astype(float) / 255.0
        out_rgb = out_rgb * (1 - bm[..., None]) + flat * bm[..., None]
    out_rgb[exact] = base[exact]
    return Image.fromarray(np.dstack([out_rgb, a * 255]).astype('uint8'), 'RGBA')


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def palette_rgb(value):
    """Parse a comma list of #rrggbb colours into an (N,3) array."""
    if value is None:
        return None
    parts = value if isinstance(value, list) else str(value).split(',')
    out = []
    for part in parts:
        s = str(part).strip().lstrip('#')
        if not re.fullmatch(r'[0-9a-fA-F]{6}', s):
            raise ValueError(f'invalid palette colour {part!r}; use #rrggbb')
        out.append([int(s[i:i + 2], 16) for i in (0, 2, 4)])
    if not out:
        raise ValueError('empty style_palette')
    return np.asarray(out, dtype=float)


def rgb_to_lab(rgb):
    c = np.asarray(rgb, dtype=float) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = c @ np.array([[0.4124564, 0.2126729, 0.0193339],
                        [0.3575761, 0.7151522, 0.1191920],
                        [0.1804375, 0.0721750, 0.9503041]])
    xyz = xyz / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]),
                     200 * (f[..., 1] - f[..., 2])], axis=-1)


def apply_palette(image, palette, strength):
    """Pull opaque pixels toward a shared art-direction palette in Lab space.

    Strength 0 leaves the result untouched; 1 hard-snaps every opaque pixel.
    Alpha, silhouette and the protected plate composite are unchanged. This is
    a deterministic post-process, so a repeat with identical inputs stays close
    even when diffusion samples drift.
    """
    if palette is None or strength <= 0:
        return image
    strength = max(0.0, min(1.0, float(strength)))
    a = np.asarray(image).astype(np.float32)
    rgb = a[..., :3]
    m = a[..., 3] > 0
    pal = np.asarray(palette, dtype=np.float32)
    lab_pal = rgb_to_lab(pal)
    flat = rgb[m]
    lab = rgb_to_lab(flat)
    # Chunk the nearest-colour search to keep memory flat at 1024 px.
    nearest = np.empty(len(flat), dtype=np.int16)
    for start in range(0, len(flat), 65536):
        chunk = lab[start:start + 65536]
        d = ((chunk[:, None, :] - lab_pal[None, :, :]) ** 2).sum(-1)
        nearest[start:start + 65536] = d.argmin(1)
    rgb[m] = flat * (1 - strength) + pal[nearest] * strength
    a[..., :3] = np.clip(rgb, 0, 255)
    return Image.fromarray(a.astype('uint8'), 'RGBA')


def upload(path, name):
    boundary = '----stylepass' + uuid.uuid4().hex
    content = Path(path).read_bytes()
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}.png"\r\n'
            f'Content-Type: image/png\r\n\r\n').encode() + content + f'\r\n--{boundary}--\r\n'.encode()
    result = json.loads(request('/upload/image', body, {'Content-Type': 'multipart/form-data; boundary=' + boundary}))
    return result['name']


def prepare_reference(path, size, name):
    im = Image.open(path).convert('RGBA')
    im.thumbnail((int(size * .82), int(size * .82)), Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA', (size, size), BG + (255,))
    canvas.alpha_composite(im, ((size - im.width) // 2, (size - im.height) // 2))
    dest = Path(name)
    canvas.convert('RGB').save(dest)
    return upload(dest, dest.stem)


def graph(subject_name, style_names, prompt, seed, denoise, size):
    g = {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': UNET, 'weight_dtype': 'default'}},
        '3': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': CLIP, 'type': 'moss_image', 'device': 'default'}},
        '8': {'class_type': 'VAELoader', 'inputs': {'vae_name': VAE}},
        '11': {'class_type': 'LoadImage', 'inputs': {'image': subject_name}},
        '2': {'class_type': 'LoraLoaderModelOnly', 'inputs': {'model': ['1', 0], 'lora_name': ADAPTER, 'strength_model': 1.0}},
        '13': {'class_type': 'SkipLayerGuidanceDiTSimple', 'inputs': {'model': ['2', 0], 'double_layers': '', 'single_layers': '22', 'start_percent': 0.0, 'end_percent': 1.0}},
        '9': {'class_type': 'VAEDecode', 'inputs': {'samples': ['7', 0], 'vae': ['8', 0]}},
        '10': {'class_type': 'SaveImage', 'inputs': {'images': ['9', 0], 'filename_prefix': 'style-pass'}},
        '12': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['11', 0], 'vae': ['8', 0]}},
    }
    images = {'images.image_0': ['11', 0]}
    for i, name in enumerate(style_names, 1):
        node = str(20 + i - 1)
        g[node] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        images[f'images.image_{i}'] = [node, 0]
    instruction = prompt + (
        '\nImage 1 is the subject: keep its shape, proportions and layout. '
        'Images 2 onward are style references only: match their shared visual art direction, '
        'materials, lighting and colors, but do not copy their objects or compositions.')
    g['4'] = {'class_type': 'TextEncodeMOSSImageEdit', 'inputs': {'clip': ['3', 0], 'vae': ['8', 0], 'prompt': instruction, 'edit_format': 'Moss-Image-Edit', 'image_strength': 1.0, **images}}
    g['5'] = {'class_type': 'TextEncodeMOSSImageEdit', 'inputs': {'clip': ['3', 0], 'vae': ['8', 0], 'prompt': 'worst quality, watermark, jpeg artifact', 'edit_format': 'Moss-Image-Edit', 'image_strength': 1.0, **images}}
    g['7'] = {'class_type': 'KSampler', 'inputs': {'model': ['13', 0], 'seed': seed, 'steps': STEPS, 'cfg': CFG, 'sampler_name': 'euler', 'scheduler': 'normal', 'positive': ['4', 0], 'negative': ['5', 0], 'latent_image': ['12', 0], 'denoise': denoise}}
    return g


def edit_prompt(prompt, brief):
    """The edit instruction: the target text plus the guide's brief, so the model is told what to change."""
    return (f'{prompt.strip()}. Repaint its colors, materials and lighting in this art direction: {brief.strip()}')


def run_one(job, key, target, cfg, guide_data, seed, denoise, size, subject_name, style_names, mode='region', tolerance=30, palette=None, palette_strength=0.0):
    out_dir = Path(job) / 'style' / slug(key)
    out = out_dir / f's{seed}.png'
    if out.exists():
        raise FileExistsError(f'{out} already exists; refusing to overwrite')
    out_dir.mkdir(parents=True, exist_ok=True)
    g = graph(subject_name, style_names, edit_prompt(target['prompt'], guide_data['brief']), seed, denoise, size)
    body = json.dumps({'prompt': g, 'client_id': uuid.uuid4().hex}).encode()
    try:
        queued = json.loads(request('/prompt', body, {'Content-Type': 'application/json'}))
    except urllib.error.HTTPError as exc:
        raise RuntimeError('ComfyUI rejected the graph: ' + exc.read().decode()) from exc
    pid = queued['prompt_id']
    print(f'{key} seed {seed}: queued {pid}', flush=True)
    start = time.time()
    while True:
        time.sleep(2)
        history = json.loads(request('/history/' + pid))
        if pid in history:
            entry = history[pid]
            if entry.get('status', {}).get('status_str') != 'success':
                raise RuntimeError(json.dumps(entry.get('status'))[:1200])
            outputs = [i for n in entry.get('outputs', {}).values() for i in n.get('images', [])]
            if len(outputs) != 1:
                raise RuntimeError(f'expected 1 output, got {len(outputs)}')
            q = urllib.parse.urlencode({k: outputs[0][k] for k in ('filename', 'subfolder', 'type')})
            raw = out_dir / f'_s{seed}-raw.png'
            raw.write_bytes(request('/view?' + q, timeout=300))
            break
        if time.time() - start > 1800:
            raise TimeoutError('generation exceeded 30 minutes')
    subject_rgb, alpha, placement = prepare_init(target['init'], size)
    styled = Image.open(raw).convert('RGB')
    result = composite(subject_rgb, alpha, styled, target.get('style_protect', []), placement, mode, tolerance)
    result = apply_palette(result, palette, palette_strength)
    out.parent.mkdir(parents=True, exist_ok=True)
    result.save(out)
    preview = Image.new('RGBA', result.size, (17, 21, 34, 255))
    preview.alpha_composite(result)
    preview.convert('RGB').save(out_dir / f's{seed}-preview.png')
    (out_dir / f's{seed}.json').write_text(json.dumps({
        'target': key, 'guide': guide_data['name'], 'seed': seed, 'denoise': denoise,
        'size': size, 'adapter': ADAPTER, 'protect': target.get('style_protect', []),
        'protect_mode': mode, 'region_tolerance': tolerance,
        'init': target['init'], 'subject': subject_name, 'references': style_names,
        'init_sha256': sha256(target['init']),
        'guide_sha256': [sha256(p) for p in guide_data['images']],
        'prompt_sha256': hashlib.sha256(target['prompt'].encode('utf-8')).hexdigest(),
        'style_palette': None if palette is None else [
            '#%02x%02x%02x' % tuple(int(v) for v in c) for c in palette],
        'palette_strength': palette_strength,
    }, indent=2), encoding='utf-8')
    print(f'{key} seed {seed}: {out}', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('job')
    parser.add_argument('--guide', default=None)
    parser.add_argument('--targets', default=None, help='comma-separated target keys')
    parser.add_argument('--seed', type=int, default=1007)
    parser.add_argument('--seeds', type=int, default=1)
    parser.add_argument('--denoise', type=float, default=0.65)
    parser.add_argument('--size', type=int, default=512)
    parser.add_argument('--protect-mode', choices=('region', 'flat', 'exact'), default=None, help='region grows and fills the init plate; flat fills each box; exact keeps init pixels')
    parser.add_argument('--region-tolerance', type=int, default=None, help='colour distance for region growth (default 30)')
    parser.add_argument('--palette', default=None, help='comma list of #rrggbb anchors; overrides job style_palette')
    parser.add_argument('--palette-strength', type=float, default=None, help='0..1 pull toward the shared palette')
    args = parser.parse_args()
    if args.seeds < 1:
        raise SystemExit('--seeds must be at least 1')
    if not 0 <= args.denoise <= 1:
        raise SystemExit('--denoise must be between 0 and 1')
    if args.size < 128 or args.size % 8:
        raise SystemExit('--size must be at least 128 and divisible by 8')
    job = args.job
    cfg = json.loads((Path(job) / 'job.json').read_text(encoding='utf-8'))
    name = args.guide or cfg.get('default_style_guide')
    if not name:
        raise SystemExit('no --guide and no default_style_guide in job.json')
    data = guide(cfg, name)
    palette = palette_rgb(args.palette if args.palette is not None else cfg.get('style_palette'))
    palette_strength = (args.palette_strength if args.palette_strength is not None
                        else float(cfg.get('palette_strength', 0.65)))
    if not 0 <= palette_strength <= 1:
        raise SystemExit('--palette-strength must be between 0 and 1')
    check_adapter()
    try:
        request('/system_stats')
    except urllib.error.URLError as exc:
        raise SystemExit(f'ComfyUI is not reachable at {SERVER}: {exc}') from exc
    selected = set(args.targets.split(',')) if args.targets else None
    keys = [k for k in cfg['targets'] if selected is None or k in selected]
    if not keys:
        raise SystemExit('no matching targets')
    work = Path(job) / 'style' / '_inputs'
    work.mkdir(parents=True, exist_ok=True)
    style_names = [prepare_reference(path, 256, work / f'ref-{i}.png') for i, path in enumerate(data['images'], 1)]
    for key in keys:
        target = cfg['targets'][key]
        if not target.get('init'):
            raise SystemExit(f'{key}: no init')
        if not isinstance(target.get('prompt'), str) or not target['prompt'].strip():
            raise SystemExit(f'{key}: no prompt')
        protect = target.get('style_protect', [])
        if not isinstance(protect, (list, tuple)):
            raise SystemExit(f'{key}: style_protect must be a list of boxes')
        mode = args.protect_mode or target.get('style_protect_mode') or cfg.get('style_protect_mode', 'region')
        if mode not in ('region', 'flat', 'exact'):
            raise SystemExit(f"{key}: style_protect_mode must be 'region', 'flat' or 'exact', got {mode!r}")
        target_denoise = float(target.get('denoise', args.denoise))
        if not 0 <= target_denoise <= 1:
            raise SystemExit(f'{key}: denoise must be between 0 and 1')
        target_seed = int(target.get('seed', args.seed))
        tolerance = args.region_tolerance or target.get('style_region_tolerance') or cfg.get('style_region_tolerance', 30)
        out_dir = Path(job) / 'style' / slug(key)
        pending = [target_seed + i * 1000 for i in range(args.seeds) if not (out_dir / f's{target_seed + i * 1000}.png').exists()]
        if not pending:
            print(f'{key}: all requested seeds exist; skipping', flush=True)
            continue
        subject_rgb, _, _ = prepare_init(target['init'], args.size)
        subject_path = work / f'{slug(key)}-subject.png'
        subject_rgb.save(subject_path)
        subject_name = upload(subject_path, subject_path.stem)
        for seed in pending:
            run_one(job, key, target, cfg, data, seed, target_denoise, args.size, subject_name, style_names, mode, tolerance, palette, palette_strength)


if __name__ == '__main__':
    main()

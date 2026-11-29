#!/usr/bin/env python3
"""Measure a preservation-first style batch instead of grading it by vibes.

    python <skill>/scripts/style_audit.py work/forge/<job> \
        --out work/forge/<job>/style-audit.json \
        --repeat 'card|ticket;work/forge/a/style/card__ticket/s1007.png;work/forge/b/style/card__ticket/s1007.png'

Reads JOB/job.json, the target inits and either the wired `asset` path when a
target declares one, or every style/<target>/s<seed>.png (newest if several).
A wired asset must have the init's exact dimensions; its alpha is compared
directly at that size. A target marked `"bleed": true` is allowed to touch the
canvas edge (full-bleed frames); other targets must keep a positive margin.
It reports, per target:

  silhouette_iou  alpha agreement with the init (the style pass should be 1.0)
  edge_margin     minimum distance from visible content to the canvas edge
  coverage        fraction of canvas covered by visible content
  palette_js      Jensen-Shannon divergence from the batch's mean RGB histogram
  guide_delta_e   share-weighted mean Lab distance to the guide's palette
  blank_std       std-dev inside protected boxes (lower is flatter)
  luma / saturation / edge_density

It fails a batch when the silhouette is not preserved, content is clipped, the
shared-palette coverage or guide colour distance is outside tolerance, or an
explicitly supplied repeat pair differs by more than the repeat tolerances.
Palette JS, luminance, saturation and blank-plate std are diagnostics, not
gates: a line icon and a filled plaque naturally have different area coverage.
It is a mechanical consistency gate, not an art critic: inspect the images too.

Defaults are calibrated for 512 px MOSS style passes:
  --min-iou .99 --min-anchor-coverage .60 --max-guide-delta-e 28
  --min-repeat-ssim .95 --max-repeat-mae .025 --max-repeat-palette-js .12

Full-bleed game assets set `"bleed": true`; their edge margin is reported but
not required to be positive. Wired assets additionally must keep the init's
exact pixel dimensions.
"""
import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

# The audit must be importable next to style_pass.py, but it must not connect to
# ComfyUI or require the edit adapter. style_pass has no import-time side effects.
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from style_pass import prepare_init, slug, palette_rgb  # noqa: E402


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def alpha_mask(im):
    return np.asarray(im.convert('RGBA').getchannel('A')) > 127


def opaque_pixels(im):
    a = np.asarray(im.convert('RGBA'))
    rgb = a[..., :3].astype(float)
    m = a[..., 3] > 127
    return rgb[m]


def palette(rgb, colors=8):
    if not len(rgb):
        return []
    # Quantise the opaque pixels only, so transparency cannot dominate.
    p = Image.fromarray(np.clip(rgb, 0, 255).astype('uint8').reshape(-1, 1, 3), 'RGB')
    q = p.quantize(colors=colors, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()[: colors * 3]
    counts = np.bincount(np.asarray(q).ravel(), minlength=colors)
    total = counts.sum()
    out = []
    for i, count in enumerate(counts):
        if count == 0:
            continue
        r, g, b = pal[i * 3:i * 3 + 3]
        out.append({'hex': '#%02x%02x%02x' % (r, g, b), 'share': float(count / total)})
    return sorted(out, key=lambda c: -c['share'])


def rgb_hist(rgb, bins=8):
    if not len(rgb):
        return np.zeros(bins ** 3)
    idx = np.clip((rgb / 256.0 * bins).astype(int), 0, bins - 1)
    h = np.zeros((bins, bins, bins))
    for r, g, b in idx:
        h[r, g, b] += 1
    total = h.sum()
    return (h / total).ravel() if total else h.ravel()


def js_divergence(p, q):
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    p = p / max(p.sum(), 1e-12)
    q = q / max(q.sum(), 1e-12)
    m = (p + q) / 2
    kl = lambda a, b: float(np.sum(a * np.log((a + 1e-12) / (b + 1e-12))))
    return max(0.0, 0.5 * kl(p, m) + 0.5 * kl(q, m))


def lab(rgb):
    """sRGB 0..255 -> CIE Lab D65."""
    c = np.asarray(rgb, dtype=float) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    x = c @ np.array([0.4124564, 0.3575761, 0.1804375])
    y = c @ np.array([0.2126729, 0.7151522, 0.0721750])
    z = c @ np.array([0.0193339, 0.1191920, 0.9503041])
    x, y, z = x / 0.95047, y / 1.0, z / 1.08883
    f = np.where((np.array([x, y, z]) > 0.008856), np.cbrt([x, y, z]), (7.787 * np.array([x, y, z]) + 16 / 116))
    return np.array([116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])])


def delta_e(a, b):
    return float(np.linalg.norm(lab(a) - lab(b)))


def anchor_coverage(rgb, anchor_lab, tolerance=18.0):
    """Share of opaque pixels close to a shared style-palette anchor."""
    if anchor_lab is None or not len(rgb):
        return None
    lab_px = np.asarray([lab(c) for c in rgb[::max(1, len(rgb) // 120000)]])
    d = np.linalg.norm(lab_px[:, None, :] - anchor_lab[None, :, :], axis=-1).min(1)
    return float((d <= tolerance).mean())


def stats(im, guide_palette):
    rgba = im.convert('RGBA')
    a = np.asarray(rgba)
    m = a[..., 3] > 127
    rgb = a[..., :3].astype(float)[m]
    ys, xs = np.nonzero(m)
    margin = 0 if not len(xs) else min(xs.min(), ys.min(), im.width - 1 - xs.max(), im.height - 1 - ys.max())
    luma = (rgb @ np.array([0.2126, 0.7152, 0.0722])) if len(rgb) else np.array([0.0])
    mx, mn = rgb.max(-1), rgb.min(-1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    gray = np.asarray(rgba.convert('L')).astype(float)
    gx = np.abs(np.diff(gray, axis=1))[:-1, :]
    gy = np.abs(np.diff(gray, axis=0))[:, :-1]
    edge = float(((gx + gy) > 24).mean())
    pal = palette(rgb)
    guide_d = None
    if guide_palette and pal:
        nearest = []
        for c in pal:
            h = c['hex'].lstrip('#')
            c_rgb = np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)])
            nearest.append((min(delta_e(c_rgb, g) for g in guide_palette), c['share']))
        guide_d = float(sum(d * s for d, s in nearest) / max(sum(s for _, s in nearest), 1e-9))
    return {
        'alpha': m,
        'palette': pal,
        'hist': rgb_hist(rgb),
        'palette_js': None,
        'guide_delta_e': guide_d,
        'edge_margin': int(margin),
        'coverage': float(m.mean()),
        'luma': float(luma.mean() / 255.0),
        'saturation': float(sat.mean()),
        'edge_density': edge,
        'width': im.width,
        'height': im.height,
    }


def blank_std(im, boxes, placement):
    if not boxes:
        return None
    a = np.asarray(im.convert('RGBA')).astype(float)
    ox, oy, w, h = placement
    vals = []
    for box in boxes:
        x0, y0, x1, y1 = box
        x0, y0 = round(ox + x0 * w), round(oy + y0 * h)
        x1, y1 = round(ox + x1 * w), round(oy + y1 * h)
        crop = a[y0:y1, x0:x1, :3]
        crop = crop[a[y0:y1, x0:x1, 3] > 127]
        if len(crop):
            vals.append(float(crop.std(axis=0).mean()))
    return float(np.mean(vals)) if vals else None


def ssim(a, b):
    a = np.asarray(a.convert('L'), dtype=float)
    b = np.asarray(b.convert('L'), dtype=float)
    ma = np.asarray(Image.fromarray(a.astype('uint8')).filter(ImageFilter.GaussianBlur(1.5)), dtype=float)
    mb = np.asarray(Image.fromarray(b.astype('uint8')).filter(ImageFilter.GaussianBlur(1.5)), dtype=float)
    va = np.asarray(Image.fromarray((a ** 2).clip(0, 255).astype('uint8')).filter(ImageFilter.GaussianBlur(1.5)), dtype=float) - ma ** 2
    vb = np.asarray(Image.fromarray((b ** 2).clip(0, 255).astype('uint8')).filter(ImageFilter.GaussianBlur(1.5)), dtype=float) - mb ** 2
    cov = np.asarray(Image.fromarray((a * b).clip(0, 255).astype('uint8')).filter(ImageFilter.GaussianBlur(1.5)), dtype=float) - ma * mb
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    return float(np.mean(((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma ** 2 + mb ** 2 + c1) * (va + vb + c2))))


def compare_repeat(path_a, path_b, min_ssim, max_mae, max_palette_js):
    a = Image.open(path_a).convert('RGBA')
    b = Image.open(path_b).convert('RGBA')
    if a.size != b.size:
        return {'ok': False, 'error': 'size mismatch', 'a': list(a.size), 'b': list(b.size)}
    aa, ba = alpha_mask(a), alpha_mask(b)
    iou = float((aa & ba).sum() / max((aa | ba).sum(), 1))
    union = aa | ba
    bg = np.full((a.height, a.width, 3), 32.0)
    ar = np.asarray(a).astype(float)[..., :3]
    br = np.asarray(b).astype(float)[..., :3]
    ac = np.where((np.asarray(a)[..., 3:4] > 127), ar, bg)
    bc = np.where((np.asarray(b)[..., 3:4] > 127), br, bg)
    mae = float(np.abs(ac - bc)[union].mean() / 255.0) if union.any() else 1.0
    p = rgb_hist(opaque_pixels(a))
    q = rgb_hist(opaque_pixels(b))
    pjs = js_divergence(p, q)
    s = ssim(a, b)
    ok = iou >= 0.99 and mae <= max_mae and pjs <= max_palette_js and s >= min_ssim
    return {'ok': ok, 'alpha_iou': iou, 'mae': mae, 'ssim': s, 'palette_js': pjs,
            'a': str(path_a), 'b': str(path_b)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('job')
    ap.add_argument('--targets', default=None, help='comma-separated target keys')
    ap.add_argument('--out', default=None)
    ap.add_argument('--reference', action='append', default=None, help='guide image(s); default: the job guide')
    ap.add_argument('--repeat', action='append', default=[], help='target;pathA;pathB (semicolon-separated)')
    ap.add_argument('--min-iou', type=float, default=0.99)
    ap.add_argument('--min-anchor-coverage', type=float, default=0.60)
    ap.add_argument('--max-guide-delta-e', type=float, default=28.0)
    ap.add_argument('--min-repeat-ssim', type=float, default=0.95)
    ap.add_argument('--max-repeat-mae', type=float, default=0.025)
    ap.add_argument('--max-repeat-palette-js', type=float, default=0.12)
    args = ap.parse_args()
    job = Path(args.job)
    cfg = json.loads((job / 'job.json').read_text(encoding='utf-8'))
    selected = set(args.targets.split(',')) if args.targets else None
    keys = [k for k in cfg['targets'] if selected is None or k in selected]
    if not keys:
        raise SystemExit('no matching targets')

    guide_paths = args.reference
    if not guide_paths:
        name = cfg.get('default_style_guide')
        g = cfg.get('style_guides', {}).get(name, {}) if name else {}
        guide_paths = g.get('images', [])
    anchors = palette_rgb(cfg.get('style_palette'))
    anchor_lab = None
    if anchors is not None:
        anchor_lab = np.asarray([lab(c) for c in anchors])
    guide_rgb = []
    for p in guide_paths:
        im = Image.open(p).convert('RGBA')
        guide_rgb.extend(opaque_pixels(im).tolist())
    guide_palette = []
    for entry in palette(np.array(guide_rgb), colors=12):
        h = entry['hex'].lstrip('#')
        guide_palette.append(np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)]))

    report = {'job': str(job), 'targets': {}, 'batch': {}, 'repeat': [], 'checks': []}
    hists = []
    for key in keys:
        target = cfg['targets'][key]
        asset = target.get('asset')
        if asset:
            out = Path(asset)
            if not out.is_file():
                report['checks'].append({'ok': False, 'check': f'{key}: wired asset present ({asset})'})
                continue
        else:
            out_dir = job / 'style' / slug(key)
            outs = sorted(out_dir.glob('s*.png')) if out_dir.exists() else []
            outs = [p for p in outs if not p.name.startswith('_') and '-preview' not in p.name]
            if not outs:
                report['checks'].append({'ok': False, 'check': f'{key}: output present'})
                continue
            out = outs[-1]
        with Image.open(out) as out_im:
            out_img = out_im.convert('RGBA')
        if asset:
            init_img = Image.open(target['init']).convert('RGBA')
            if out_img.size != init_img.size:
                report['checks'].append({
                    'ok': False,
                    'check': f'{key}: asset dimensions {out_img.size} match init {init_img.size}',
                })
                continue
            oa = alpha_mask(out_img)
            sa = alpha_mask(init_img)
            placement = (0, 0, out_img.width, out_img.height)
        else:
            subj, alpha, placement = prepare_init(target['init'], out_img.width)
            oa = alpha_mask(out_img)
            sa = np.asarray(alpha) > 127
        iou = float((oa & sa).sum() / max((oa | sa).sum(), 1))
        boxes = [b.get('box') if isinstance(b, dict) else b for b in target.get('style_protect', [])]
        entry = stats(out_img, guide_palette)
        entry.update({
            'path': str(out),
            'asset': bool(asset),
            'bleed': bool(target.get('bleed', False)),
            'init': target['init'],
            'anchor_coverage': anchor_coverage(np.asarray(out_img)[..., :3].astype(float)[oa], anchor_lab),
            'init_sha256': sha256(target['init']),
            'output_sha256': sha256(out),
            'silhouette_iou': iou,
            'blank_std': blank_std(out_img, boxes, placement),
        })
        hists.append(entry['hist'])
        entry.pop('alpha', None)
        report['targets'][key] = entry
        report['checks'].append({'ok': iou >= args.min_iou, 'check': f'{key}: silhouette IoU {iou:.4f} >= {args.min_iou}'})
        report['checks'].append({
            'ok': entry['edge_margin'] >= 0 if entry['bleed'] else entry['edge_margin'] > 0,
            'check': f'{key}: edge margin {entry["edge_margin"]}px {"allowed (full bleed)" if entry["bleed"] else "> 0"}',
        })
        if entry['anchor_coverage'] is not None:
            report['checks'].append({'ok': entry['anchor_coverage'] >= args.min_anchor_coverage,
                                     'check': f'{key}: shared-palette coverage {entry["anchor_coverage"]:.3f} >= {args.min_anchor_coverage}'})

    if hists:
        mean_hist = np.mean(hists, axis=0)
        for key in report['targets']:
            e = report['targets'][key]
            e['palette_js'] = js_divergence(e.pop('hist'), mean_hist)
        vals = [e for e in report['targets'].values()]
        report['batch'] = {
            'targets': len(vals),
            'palette_js_max': max(e['palette_js'] for e in vals),
            'palette_js_mean': float(np.mean([e['palette_js'] for e in vals])),
            'luma_min': min(e['luma'] for e in vals), 'luma_max': max(e['luma'] for e in vals),
            'saturation_min': min(e['saturation'] for e in vals), 'saturation_max': max(e['saturation'] for e in vals),
            'edge_density_min': min(e['edge_density'] for e in vals), 'edge_density_max': max(e['edge_density'] for e in vals),
            'guide_delta_e_mean': float(np.mean([e['guide_delta_e'] for e in vals if e['guide_delta_e'] is not None])),
            'anchor_coverage_min': min(e['anchor_coverage'] for e in vals if e['anchor_coverage'] is not None) if any(e['anchor_coverage'] is not None for e in vals) else None,
        }
        gd = report['batch']['guide_delta_e_mean']
        report['checks'].append({'ok': gd <= args.max_guide_delta_e,
                                 'check': f'mean guide deltaE {gd:.1f} <= {args.max_guide_delta_e}'})

    for spec in args.repeat:
        # Split from the right so Windows drive letters and colons in paths survive.
        try:
            target, a, b = spec.split(';')
        except ValueError:
            report['repeat'].append({'ok': False, 'error': f'bad --repeat {spec!r}; use target;pathA;pathB'})
            continue
        r = compare_repeat(a, b, args.min_repeat_ssim, args.max_repeat_mae, args.max_repeat_palette_js)
        r['target'] = target
        report['repeat'].append(r)
        report['checks'].append({'ok': r.get('ok', False), 'check': f'{target}: repeat within tolerance'})

    report['ok'] = all(c['ok'] for c in report['checks'])
    out = Path(args.out) if args.out else job / 'style-audit.json'
    out.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({'ok': report['ok'], 'out': str(out), 'failures': [c for c in report['checks'] if not c['ok']]}, indent=2))
    if not report['ok']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

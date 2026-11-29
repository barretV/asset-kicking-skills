#!/usr/bin/env python3
"""Export a style-pass result back to the real game asset's dimensions.

    python <skill>/scripts/style_export.py art/forging/ui-slice --force

The style pass deliberately works on a square canvas and fits the subject with
a margin. A game asset usually has its own aspect ratio and may be full-bleed,
so copying the square result directly changes its layout. This exporter:

1. crops the generated result to its visible content;
2. resizes that content to the init's visible content size;
3. pastes it into a canvas the exact size of the original init;
4. uses the init's alpha channel exactly.

The asset therefore keeps the real path's dimensions and alpha silhouette, while
the painted pixels come from the style pass. It refuses to overwrite an asset
unless `--force` is supplied.

Each target in job.json needs `init` and `asset`. The style source is
`style/<target>/s<seed>.png`; use `--seed` to choose a seed. A provenance report
is written to `JOB/exported.json` by default with both hashes and the style-pass
metadata, so the wired file is traceable to its input and parameters.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from style_pass import slug  # noqa: E402


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def visible_bbox(image):
    bbox = image.convert('RGBA').getchannel('A').getbbox()
    if not bbox:
        raise ValueError('image has no visible pixels')
    return bbox


def export_one(job, key, target, seed, force, asset_dir=None):
    asset = target.get('asset')
    init_path = target.get('init')
    if not asset or not init_path:
        raise ValueError(f'{key}: both `init` and `asset` are required')
    if asset_dir:
        asset = str(Path(asset_dir) / Path(asset).name)
    target_seed = int(target.get('seed', seed))
    source = Path(job) / 'style' / slug(key) / f's{target_seed}.png'
    if not source.is_file():
        raise FileNotFoundError(f'{key}: missing style result {source}')
    asset_path = Path(asset)
    if asset_path.exists() and not force:
        raise FileExistsError(f'{asset_path} already exists; refusing to overwrite (use --force)')
    init = Image.open(init_path).convert('RGBA')
    init_box = visible_bbox(init)
    content_w, content_h = init_box[2] - init_box[0], init_box[3] - init_box[1]
    styled = Image.open(source).convert('RGBA')
    style_box = visible_bbox(styled)
    content = styled.crop(style_box).resize((content_w, content_h), Image.Resampling.LANCZOS)
    alpha = init.getchannel('A')
    out = Image.new('RGBA', init.size, (0, 0, 0, 0))
    out.paste(content.convert('RGB'), (init_box[0], init_box[1]))
    out.putalpha(alpha)
    asset_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(asset_path, optimize=True)
    meta_path = source.with_suffix('.json')
    style_meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.is_file() else {}
    return {
        'target': key,
        'asset': str(asset_path).replace('\\', '/'),
        'init': str(init_path).replace('\\', '/'),
        'style_source': str(source).replace('\\', '/'),
        'width': out.width,
        'height': out.height,
        'init_sha256': sha256(init_path),
        'style_source_sha256': sha256(source),
        'asset_sha256': sha256(asset_path),
        'seed': target_seed,
        'style_metadata': style_meta,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('job')
    ap.add_argument('--seed', type=int, default=1007)
    ap.add_argument('--targets', default=None, help='comma-separated target keys')
    ap.add_argument('--asset-dir', default=None, help='optional directory for repeat exports; keeps the original filenames')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--report', default=None, help='default: JOB/exported.json')
    args = ap.parse_args()
    job = Path(args.job)
    cfg = json.loads((job / 'job.json').read_text(encoding='utf-8'))
    selected = set(args.targets.split(',')) if args.targets else None
    keys = [k for k in cfg['targets'] if selected is None or k in selected]
    if not keys:
        raise SystemExit('no matching targets')
    rows = [export_one(job, key, cfg['targets'][key], args.seed, args.force, args.asset_dir) for key in keys]
    report_path = Path(args.report) if args.report else job / 'exported.json'
    report_path.parent.mkdir(parents=True, exist_ok=True)
    # Partial exports are normal when one target is revised. Merge by target
    # instead of dropping the provenance of every untouched asset.
    previous = {'exports': []}
    if report_path.is_file():
        try:
            previous = json.loads(report_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            previous = {'exports': []}
    by_target = {row.get('target'): row for row in previous.get('exports', []) if row.get('target')}
    for row in rows:
        by_target[row['target']] = row
    merged = [by_target[key] for key in cfg['targets'] if key in by_target]
    report_path.write_text(json.dumps({'seed': args.seed, 'exports': merged}, indent=2), encoding='utf-8')
    print(json.dumps({'ok': True, 'report': str(report_path), 'exports': rows}, indent=2))


if __name__ == '__main__':
    main()

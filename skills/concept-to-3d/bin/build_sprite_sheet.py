"""Assemble rendered RGBA frames into a vertical sprite sheet with metadata.

    python bin/build_sprite_sheet.py rendered-frames/ sheet.png metadata.json \
      --frames 8 --fps 12 --outline 3 --sheet-url art/ui/sigil-idle.png

The default layout is one column (a vertical strip); pass --columns N for a
horizontal or grid atlas. The outline is derived from the rendered alpha, not
painted by hand. That keeps the frame silhouettes identical while giving the
asset the same dark edge as the game's toon-shaded meshes.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path

from PIL import Image, ImageFilter


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def outline(frame, radius, color):
    if radius <= 0:
        return frame
    alpha = frame.getchannel('A')
    grown = alpha.filter(ImageFilter.MaxFilter(radius * 2 + 1))
    edge = Image.new('RGBA', frame.size, color + (0,))
    edge.putalpha(grown)
    return Image.alpha_composite(edge, frame)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('frames_dir')
    ap.add_argument('sheet')
    ap.add_argument('metadata')
    ap.add_argument('--frames', type=int, default=8)
    ap.add_argument('--fps', type=float, default=12)
    ap.add_argument('--outline', type=int, default=3)
    ap.add_argument('--columns', type=int, default=1)
    ap.add_argument('--outline-color', default='#1a1028')
    ap.add_argument('--sheet-url', required=True)
    ap.add_argument('--source')
    args = ap.parse_args()

    files = [Path(args.frames_dir) / f'frame-{i:02d}.png' for i in range(args.frames)]
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise SystemExit('missing frames: ' + ', '.join(missing))
    rgb = tuple(int(args.outline_color.lstrip('#')[i:i + 2], 16) for i in (0, 2, 4))
    frames = []
    for p in files:
        im = Image.open(p).convert('RGBA')
        frames.append(outline(im, args.outline, rgb))
    w, h = frames[0].size
    if args.columns < 1:
        raise SystemExit('--columns must be at least 1')
    if any(im.size != (w, h) for im in frames):
        raise SystemExit('frames do not share one canvas size')
    rows = (args.frames + args.columns - 1) // args.columns
    sheet = Image.new('RGBA', (w * args.columns, h * rows), (0, 0, 0, 0))
    for i, im in enumerate(frames):
        row, col = divmod(i, args.columns)
        sheet.alpha_composite(im, (col * w, row * h))
    os.makedirs(os.path.dirname(os.path.abspath(args.sheet)), exist_ok=True)
    sheet.save(args.sheet, optimize=True)

    meta = {
        'sheet': args.sheet_url,
        'frameWidth': w,
        'frameHeight': h,
        'columns': args.columns,
        'rows': rows,
        'frames': args.frames,
        'fps': args.fps,
        'duration': round(args.frames / args.fps, 4),
        'loop': True,
        'outline': args.outline,
        'frameSha256': [sha256(p) for p in files],
        'sheetSha256': sha256(args.sheet),
    }
    if args.source:
        meta['source'] = args.source
        meta['sourceSha256'] = sha256(args.source)
    os.makedirs(os.path.dirname(os.path.abspath(args.metadata)), exist_ok=True)
    with open(args.metadata, 'w', encoding='utf-8') as fh:
        json.dump(meta, fh, indent=2)
    print('SHEET', json.dumps(meta))


if __name__ == '__main__':
    main()

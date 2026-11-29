"""Tests for the game-target half of concept-to-3d.

Run without Blender or a GPU:

    python -m unittest skills/concept-to-3d/bin/test_game_pipeline.py

The Blender passes are integration tools; this covers the deterministic
composer that turns their frames into the shipped sheet and timing metadata.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
BUILD = HERE / 'build_sprite_sheet.py'


class SpriteSheetTest(unittest.TestCase):
    def make_frames(self, root, size=24, count=8):
        frames = root / 'frames'
        frames.mkdir()
        for i in range(count):
            im = Image.new('RGBA', (size, size), (0, 0, 0, 0))
            draw = ImageDraw.Draw(im)
            offset = (i % 3) - 1
            draw.ellipse((3 + offset, 4, size - 3 + offset, size - 2), fill=(56, 245, 255, 255))
            draw.ellipse((7, 8, 11, 12), fill=(26, 16, 40, 255))
            im.save(frames / f'frame-{i:02d}.png')
        return frames

    def run_build(self, root, frames, columns=1):
        sheet = root / 'sheet.png'
        meta = root / 'meta.json'
        subprocess.run([
            sys.executable, str(BUILD), str(frames), str(sheet), str(meta),
            '--frames', '8', '--fps', '12', '--outline', '2',
            '--columns', str(columns), '--sheet-url', 'art/ui/test.png',
        ], check=True, capture_output=True, text=True)
        return sheet, json.loads(meta.read_text(encoding='utf-8'))

    def test_vertical_strip_and_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            frames = self.make_frames(root)
            sheet, meta = self.run_build(root, frames)
            with Image.open(sheet) as im:
                self.assertEqual(im.size, (24, 192))
            self.assertEqual(meta['columns'], 1)
            self.assertEqual(meta['rows'], 8)
            self.assertEqual(meta['frames'], 8)
            self.assertEqual(meta['fps'], 12)
            self.assertAlmostEqual(meta['duration'], 8 / 12, places=3)
            self.assertEqual(meta['sheet'], 'art/ui/test.png')
            self.assertEqual(len(meta['frameSha256']), 8)
            self.assertNotEqual(meta['frameSha256'][0], meta['frameSha256'][1])

    def test_grid_and_repeat_are_byte_identical(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            frames = self.make_frames(root)
            first, meta1 = self.run_build(root, frames, columns=2)
            first_bytes = first.read_bytes()
            second, meta2 = self.run_build(root, frames, columns=2)
            with Image.open(second) as im:
                self.assertEqual(im.size, (48, 96))
            self.assertEqual(meta2['columns'], 2)
            self.assertEqual(meta2['rows'], 4)
            self.assertEqual(first_bytes, second.read_bytes())
            self.assertEqual(meta1['sheetSha256'], meta2['sheetSha256'])

    def test_rejects_missing_frame(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            frames = self.make_frames(root)
            (frames / 'frame-07.png').unlink()
            sheet = root / 'sheet.png'
            meta = root / 'meta.json'
            proc = subprocess.run([
                sys.executable, str(BUILD), str(frames), str(sheet), str(meta),
                '--frames', '8', '--sheet-url', 'art/ui/test.png',
            ], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('missing frames', proc.stderr + proc.stdout)


if __name__ == '__main__':
    unittest.main()

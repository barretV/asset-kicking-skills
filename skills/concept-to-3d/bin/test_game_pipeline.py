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
TEXTURE = HERE / 'prepare_concept_texture.py'
SKILL = HERE.parent / 'SKILL.md'


class GameStackContractTest(unittest.TestCase):
    """The skill must not hand game assets to a different render stack."""

    def test_skill_requires_three_r3f_postprocessing(self):
        text = SKILL.read_text(encoding='utf-8')
        heading = '## Game render stack (required)'
        self.assertIn(heading, text)
        section = text.split(heading, 1)[1].split('\n## ', 1)[0]
        self.assertIn('must render with', section)
        self.assertIn('**Three.js**', section)
        self.assertIn('**React Three Fiber**', section)
        self.assertIn('**`@react-three/postprocessing`**', section)
        self.assertIn('`EffectComposer`', section)
        self.assertIn('linked **and used**', section)
        self.assertNotIn('optional', section.lower())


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


class ConceptTextureTest(unittest.TestCase):
    def make_concept(self, root):
        im = Image.new('RGBA', (96, 96), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        draw.ellipse((22, 12, 74, 62), fill=(49, 40, 190, 255), outline=(214, 169, 74, 255), width=4)
        # Detached violet floor shadow in the bottom band, like MOSS adds.
        draw.ellipse((28, 76, 82, 92), fill=(128, 110, 220, 255))
        return im

    def run_prepare(self, root, source):
        out = root / 'texture.png'
        report = root / 'texture.json'
        subprocess.run([
            sys.executable, str(TEXTURE), str(source), str(out),
            '--max-px', '64', '--drop-shadow', '--drop-bottom-islands',
            '--report', str(report),
        ], check=True, capture_output=True, text=True)
        return out, json.loads(report.read_text(encoding='utf-8'))

    def test_crops_bottom_shadow_and_writes_opaque_texture(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'concept.png'
            self.make_concept(root).save(source)
            out, report = self.run_prepare(root, source)
            with Image.open(out) as im:
                self.assertEqual(im.mode, 'RGB')
                self.assertLessEqual(max(im.size), 64)
                self.assertTrue(report['opaque'])
                self.assertTrue(report['drop_shadow'])

    def test_texture_repeat_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'concept.png'
            self.make_concept(root).save(source)
            first, _ = self.run_prepare(root, source)
            first_bytes = first.read_bytes()
            second, _ = self.run_prepare(root, source)
            self.assertEqual(first_bytes, second.read_bytes())

    def test_rejects_fully_transparent_concept(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'empty.png'
            Image.new('RGBA', (32, 32), (0, 0, 0, 0)).save(source)
            proc = subprocess.run([
                sys.executable, str(TEXTURE), str(source), str(root / 'out.png'),
            ], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('empty', proc.stderr + proc.stdout)


if __name__ == '__main__':
    unittest.main()

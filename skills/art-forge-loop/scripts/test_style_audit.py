import importlib.util
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name + '_test', HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sp = load('style_pass')
sa = load('style_audit')


class StyleAuditTest(unittest.TestCase):
    def test_palette_lock_preserves_alpha_and_pulls_color(self):
        im = Image.new('RGBA', (32, 20), (0, 0, 0, 0))
        for x in range(8, 24):
            for y in range(4, 16):
                im.putpixel((x, y), (200, 40, 30, 255))
        out = sp.apply_palette(im, sp.palette_rgb('#0b1024,#c79a45'), 0.75)
        self.assertTrue(np.array_equal(np.asarray(out.getchannel('A')), np.asarray(im.getchannel('A'))))
        before = np.asarray(im)[4:16, 8:24, :3].mean((0, 1))
        after = np.asarray(out)[4:16, 8:24, :3].mean((0, 1))
        self.assertGreater(float(np.linalg.norm(after - before)), 10)
        self.assertTrue(np.all(np.asarray(out)[..., 3][np.asarray(im)[..., 3] == 0] == 0))

    def test_repeat_identical_and_different(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td) / 'a.png'
            b = Path(td) / 'b.png'
            im = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
            for x in range(8, 56):
                for y in range(20, 44):
                    im.putpixel((x, y), (20, 40, 90, 255))
            im.save(a)
            im.save(b)
            same = sa.compare_repeat(a, b, 0.95, 0.025, 0.12)
            self.assertTrue(same['ok'])
            self.assertEqual(same['mae'], 0.0)
            self.assertEqual(same['ssim'], 1.0)
            changed = im.copy()
            for x in range(8, 56):
                for y in range(20, 44):
                    changed.putpixel((x, y), (255, 0, 0, 255))
            changed.save(b)
            diff = sa.compare_repeat(a, b, 0.95, 0.001, 0.0)
            self.assertFalse(diff['ok'])
            self.assertGreater(diff['mae'], 0.0)

    def test_palette_parser_rejects_bad_color(self):
        with self.assertRaises(ValueError):
            sp.palette_rgb('#12345')
        self.assertEqual(sp.palette_rgb('#0b1024').shape, (1, 3))

    def test_anchor_coverage_is_high_for_palette_pixels(self):
        anchors = sp.rgb_to_lab(sp.palette_rgb('#0b1024,#c79a45'))
        pixels = np.array([[11, 16, 36], [199, 154, 69], [255, 0, 255]], dtype=float)
        coverage = sa.anchor_coverage(pixels, anchors, tolerance=18)
        self.assertGreater(coverage, 0.5)


if __name__ == '__main__':
    unittest.main()

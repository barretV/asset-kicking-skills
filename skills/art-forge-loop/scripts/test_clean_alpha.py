import importlib.util
from pathlib import Path
import unittest

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('clean_alpha_test', HERE / 'clean_alpha.py')
ca = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ca)

KEY = (208, 200, 216)


def card(shadow=True, specks=True, fringe=True):
    """A red disc with a black outline on the forge lavender, plus the usual leftovers."""
    im = Image.new('RGB', (200, 200), KEY)
    d = ImageDraw.Draw(im)
    if shadow:
        d.ellipse((70, 150, 170, 180), fill=(150, 138, 205))     # drop shadow in a darker lavender
    d.ellipse((50, 40, 150, 140), fill=(10, 10, 12))            # outline
    d.ellipse((56, 46, 144, 134), fill=(220, 40, 40))           # body
    if fringe:
        d.ellipse((47, 37, 153, 143), outline=(214, 206, 222))  # pale rim hugging the outline
    if specks:
        for x, y in ((15, 15), (180, 20), (20, 180)):
            d.rectangle((x, y, x + 2, y + 2), fill=(240, 230, 200))
    return im


def matte_for(im, include_shadow=False):
    m = Image.new('L', im.size, 0)
    d = ImageDraw.Draw(m)
    d.ellipse((50, 40, 150, 140), fill=255)
    if include_shadow:
        d.ellipse((70, 150, 170, 180), fill=255)
    return m


class CleanAlphaTest(unittest.TestCase):
    def run_clean(self, im, matte):
        old = ca.ai_matte
        ca.ai_matte = lambda img, how='auto': (matte, 'test') if matte is not None else (None, 'none')
        try:
            return ca.clean(im, matte='auto')
        finally:
            ca.ai_matte = old

    def test_specks_haze_and_rim_are_removed_without_a_matte(self):
        out, info = self.run_clean(card(shadow=False), None)
        a = np.asarray(out)
        self.assertTrue(info['clean'], info)
        self.assertEqual(int(a[16, 16, 3]), 0)           # speck gone
        self.assertGreater(int(a[90, 100, 3]), 250)      # body kept
        # no visible pixel on the rim is still lavender
        on = a[..., 3] > 0
        rim = on & ~ca.erode(on, 2)
        d = np.sqrt(((a[..., :3].astype(int) - KEY) ** 2).sum(-1))
        self.assertEqual(int((rim & (d < 36)).sum()), 0)

    def test_matte_removes_a_darker_background_shadow(self):
        im = card()
        out, info = self.run_clean(im, matte_for(im))
        a = np.asarray(out)
        self.assertEqual(info['matte'], 'test')
        self.assertEqual(int(a[165, 120, 3]), 0)         # the shadow colour rules could not catch
        self.assertGreater(int(a[90, 100, 3]), 250)

    def test_outline_survives_a_matte_that_sits_inside_it(self):
        # BiRefNet's edge lands a pixel or two inside an ink outline; the outline must stay whole and black
        im = card(fringe=False)
        m = Image.new('L', im.size, 0)
        ImageDraw.Draw(m).ellipse((53, 43, 147, 137), fill=255)
        before = np.asarray(ca.clean(im, matte='none')[0])
        out, info = self.run_clean(im, m)
        a = np.asarray(out)
        self.assertEqual(info['matte'], 'test')
        ink = lambda arr: int(((arr[..., 3] == 255) & (arr[..., :3].max(-1) < 80)).sum())
        self.assertEqual(ink(a), ink(before))             # not one outline pixel lost or recoloured
        self.assertEqual(int(a[165, 120, 3]), 0)          # the shadow still goes

    def test_without_matte_the_shadow_survives(self):
        # documents why the AI matte matters: colour alone keeps a darker-lavender shadow
        out, _ = self.run_clean(card(), None)
        self.assertGreater(int(np.asarray(out)[165, 120, 3]), 0)

    def test_a_matte_that_disagrees_is_ignored(self):
        im = card(shadow=False)
        bad = Image.new('L', im.size, 0)                  # says everything is background
        out, info = self.run_clean(im, bad)
        self.assertEqual(info['matte'], 'none')
        self.assertGreater(int(np.asarray(out)[90, 100, 3]), 250)

    def test_check_flags_a_dirty_cutout(self):
        rgba = np.zeros((60, 60, 4), np.uint8)
        rgba[10:50, 10:50] = (200, 40, 40, 255)
        rgba[2:4, 2:4] = (240, 230, 200, 255)             # a floating speck
        rgba[30, 56] = (200, 40, 40, 10)                  # faint haze apart from the shape
        info = ca.report(rgba, np.array(KEY, float))
        self.assertFalse(info['clean'])
        self.assertGreaterEqual(info['islands'], 1)
        self.assertEqual(info['haze_px'], 1)

    def test_kept_edge_is_the_original_alpha(self):
        # the cleanup must never redraw a good edge: away from removed shadows, alpha is byte-identical
        rgba = np.zeros((80, 80, 4), np.uint8)
        yy, xx = np.mgrid[:80, :80]
        r = np.sqrt((yy - 40) ** 2 + (xx - 40) ** 2)
        rgba[..., 3] = np.clip((30 - r) * 128 + 128, 0, 255).astype(np.uint8)   # anti-aliased disc
        rgba[..., :3] = (12, 12, 16)
        m = Image.fromarray(((r < 29) * 255).astype(np.uint8))
        out, info = self.run_clean(Image.fromarray(rgba), m)
        a = np.asarray(out)
        self.assertEqual(info['matte'], 'test')
        self.assertTrue((a[..., 3] == rgba[..., 3]).all())


if __name__ == '__main__':
    unittest.main()

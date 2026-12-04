import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('style_pass_test', HERE / 'style_pass.py')
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)


class StylePassTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.getcwd()
        os.chdir(self.tmp.name)
        Image.new('RGBA', (20, 12), 'white').save('ref.png')
        init = Image.new('RGBA', (100, 40), (0, 0, 0, 0))
        for x in range(10, 90):
            for y in range(8, 32):
                init.putpixel((x, y), (30, 45, 80, 255))
        init.save('init.png')

    def tearDown(self):
        os.chdir(self.old)
        self.tmp.cleanup()

    def cfg(self):
        return {'style_guides': {'game': {'brief': 'indigo and brass', 'images': ['ref.png']}},
                'targets': {'card|ticket': {'prompt': 'ticket', 'init': 'init.png',
                                            'style_protect': [[0.3, 0.3, 0.7, 0.7]]}}}

    def test_guide_validation(self):
        self.assertEqual(sp.guide(self.cfg(), 'game')['name'], 'game')
        with self.assertRaisesRegex(ValueError, 'unknown'):
            sp.guide(self.cfg(), 'missing')
        bad = self.cfg(); bad['style_guides']['game']['images'] = ['absent.png']
        with self.assertRaisesRegex(ValueError, 'missing reference'):
            sp.guide(bad, 'game')

    def test_prepare_and_composite_preserve_silhouette_and_box(self):
        subject, alpha, placement = sp.prepare_init('init.png', 64)
        styled = Image.new('RGB', (64, 64), (200, 30, 30))
        out = sp.composite(subject, alpha, styled, [[0.3, 0.3, 0.7, 0.7]], placement, 'exact')
        out_a = np.asarray(out.getchannel('A'))
        self.assertTrue(np.array_equal(out_a, np.asarray(alpha)))
        box = sp.protected_mask([[0.3, 0.3, 0.7, 0.7]], placement, 64)
        self.assertTrue(box.any())
        self.assertTrue(np.array_equal(np.asarray(out.convert('RGB'))[box], np.asarray(subject)[box]))
        outside = (np.asarray(alpha) > 0) & ~box
        self.assertFalse(np.array_equal(np.asarray(out.convert('RGB'))[outside], np.asarray(subject)[outside]))

    def test_flat_plate_is_uniform_and_blends(self):
        square = Image.new('RGBA', (100, 100), (0, 0, 0, 0))
        for x in range(10, 90):
            for y in range(10, 90):
                square.putpixel((x, y), (30, 45, 80, 255))
        square.save('square.png')
        subject, alpha, placement = sp.prepare_init('square.png', 64)
        styled = Image.new('RGB', (64, 64), (20, 90, 160))
        out = sp.composite(subject, alpha, styled, [[0.3, 0.3, 0.7, 0.7]], placement, 'flat')
        self.assertTrue(np.array_equal(np.asarray(out.getchannel('A')), np.asarray(alpha)))
        x0, y0, x1, y1 = next(sp.protect_pixels([[0.3, 0.3, 0.7, 0.7]], placement))
        plate = np.asarray(out.convert('RGB'))[y0 + 3:y1 - 3, x0 + 3:x1 - 3]
        self.assertLess(float(plate.std(axis=(0, 1)).max()), 1.0)
        self.assertTrue(np.allclose(plate[0, 0], [20, 90, 160], atol=2))

    def test_region_plate_with_exact_emblem(self):
        square = Image.new('RGBA', (100, 100), (0, 0, 0, 0))
        for x in range(10, 90):
            for y in range(10, 90):
                color = (210, 150, 40, 255) if 40 <= x < 60 and 40 <= y < 60 else (30, 45, 80, 255)
                square.putpixel((x, y), color)
        square.save('emblem.png')
        subject, alpha, placement = sp.prepare_init('emblem.png', 64)
        styled = Image.new('RGB', (64, 64), (20, 90, 160))
        out = sp.composite(subject, alpha, styled,
                           [[0.2, 0.2, 0.8, 0.8], {'box': [0.4, 0.4, 0.6, 0.6], 'mode': 'exact'}],
                           placement, 'region')
        exact_box = sp.protected_mask([[0.4, 0.4, 0.6, 0.6]], placement, 64)
        self.assertTrue(np.array_equal(np.asarray(out.convert('RGB'))[exact_box], np.asarray(subject)[exact_box]))
        self.assertTrue(np.array_equal(np.asarray(out.getchannel('A')), np.asarray(alpha)))

    def test_region_plate_does_not_leak_across_transparency(self):
        two = Image.new('RGBA', (100, 100), (0, 0, 0, 0))
        for x in range(10, 30):
            for y in range(10, 30):
                two.putpixel((x, y), (25, 40, 70, 255))
        for x in range(60, 80):
            for y in range(10, 30):
                two.putpixel((x, y), (25, 40, 70, 255))
        two.save('two.png')
        subject, alpha, placement = sp.prepare_init('two.png', 100, 0.8)
        mask = sp.region_mask(subject, alpha, [0.05, 0.3, 0.2, 0.7], placement)
        ox, oy, w, h = placement
        k = w / 70.0
        self.assertTrue(mask[int(oy + 10 * k), int(ox + 10 * k)])
        self.assertFalse(mask[int(oy + 10 * k), int(ox + 60 * k)])
        self.assertFalse(np.any(mask & (np.asarray(alpha) == 0)))

    def test_graph_wiring(self):
        g = sp.graph('subject.png', ['a.png', 'b.png'], 'A ticket', 1007, 0.65, 512)
        self.assertEqual(g['2']['inputs']['lora_name'], sp.ADAPTER)
        self.assertEqual(g['7']['inputs']['seed'], 1007)
        self.assertEqual(g['7']['inputs']['denoise'], 0.65)
        self.assertEqual(g['7']['inputs']['latent_image'], ['12', 0])
        self.assertNotIn('6', g)
        self.assertEqual(g['12']['class_type'], 'VAEEncode')
        self.assertEqual(g['4']['inputs']['images.image_0'], ['11', 0])
        self.assertEqual(g['4']['inputs']['images.image_2'], ['21', 0])
        self.assertIn('style references only', g['4']['inputs']['prompt'])

    def test_brief_reaches_the_edit_prompt(self):
        # the guide's brief is what tells the edit model to change anything; without it the
        # result came back as a near copy of the subject
        text = sp.edit_prompt('A ticket', 'violet crystal, pale stone')
        self.assertIn('A ticket', text)
        self.assertIn('violet crystal, pale stone', text)
        g = sp.graph('subject.png', ['a.png'], text, 1007, 0.65, 512)
        self.assertIn('violet crystal, pale stone', g['4']['inputs']['prompt'])

    def test_existing_output_refused(self):
        job = Path('job'); (job / 'style' / 'card__ticket').mkdir(parents=True)
        (job / 'style' / 'card__ticket' / 's1007.png').write_bytes(b'keep')
        with self.assertRaises(FileExistsError):
            sp.run_one(str(job), 'card|ticket', {'init': 'init.png', 'prompt': 'ticket'}, {}, {'name': 'game'}, 1007, .65, 512, 's', [], 'flat')
        self.assertEqual((job / 'style' / 'card__ticket' / 's1007.png').read_bytes(), b'keep')


if __name__ == '__main__':
    unittest.main()

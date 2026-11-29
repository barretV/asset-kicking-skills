import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name + '_export_test', HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


se = load('style_export')


class StyleExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.getcwd()
        os.chdir(self.tmp.name)
        self.job = Path('job')
        (self.job / 'style' / 'card__ticket').mkdir(parents=True)
        init = Image.new('RGBA', (100, 40), (0, 0, 0, 0))
        for x in range(10, 90):
            for y in range(8, 32):
                init.putpixel((x, y), (30, 45, 80, 255))
        init.save('init.png')
        styled = Image.new('RGBA', (512, 512), (0, 0, 0, 0))
        for x in range(46, 466):
            for y in range(201, 311):
                styled.putpixel((x, y), (200, 100, 40, 255))
        styled.save(self.job / 'style' / 'card__ticket' / 's1007.png')
        (self.job / 'style' / 'card__ticket' / 's1007.json').write_text(json.dumps({'seed': 1007, 'denoise': 0.55}))
        (self.job / 'job.json').write_text(json.dumps({'targets': {
            'card|ticket': {'init': 'init.png', 'asset': 'public/art/ui/card.png'}
        }}))

    def tearDown(self):
        os.chdir(self.old)
        self.tmp.cleanup()

    def test_export_uses_original_dimensions_and_exact_alpha(self):
        row = se.export_one(self.job, 'card|ticket', {
            'init': 'init.png', 'asset': 'public/art/ui/card.png'
        }, 1007, False)
        out = Image.open('public/art/ui/card.png').convert('RGBA')
        init = Image.open('init.png').convert('RGBA')
        self.assertEqual(out.size, init.size)
        self.assertTrue(np.array_equal(np.asarray(out.getchannel('A')), np.asarray(init.getchannel('A'))))
        self.assertEqual(row['width'], 100)
        self.assertEqual(row['height'], 40)
        self.assertEqual(row['asset_sha256'], se.sha256('public/art/ui/card.png'))
        self.assertEqual(row['style_metadata']['denoise'], 0.55)
        visible = np.asarray(out)[8:32, 10:90, :3]
        self.assertTrue(np.all(visible[..., 0] > 150))

    def test_refuses_to_overwrite_without_force(self):
        se.export_one(self.job, 'card|ticket', {
            'init': 'init.png', 'asset': 'public/art/ui/card.png'
        }, 1007, False)
        with self.assertRaises(FileExistsError):
            se.export_one(self.job, 'card|ticket', {
                'init': 'init.png', 'asset': 'public/art/ui/card.png'
            }, 1007, False)

    def test_missing_style_source_fails(self):
        with self.assertRaises(FileNotFoundError):
            se.export_one(self.job, 'card|ticket', {
                'init': 'init.png', 'asset': 'public/art/ui/card.png'
            }, 2007, False)

    def test_target_seed_and_asset_dir_override(self):
        target = {'init': 'init.png', 'asset': 'public/art/ui/card.png', 'seed': 1007}
        row = se.export_one(self.job, 'card|ticket', target, 2007, False, 'repeat-assets')
        self.assertEqual(row['seed'], 1007)
        self.assertEqual(row['asset'], 'repeat-assets/card.png')
        self.assertTrue(Path('repeat-assets/card.png').is_file())


if __name__ == '__main__':
    unittest.main()

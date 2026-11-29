import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('forge_loop_style_test', HERE / 'forge_loop.py')
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)


class StyleGuidesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.job = Path('job'); self.job.mkdir()
        for name, color in [('init.png', 'red'), ('global.png', 'blue'), ('hud.png', 'green')]:
            Image.new('RGBA', (32, 24), color).save(name)
        self.cfg = dict(f.DEFAULTS, mode='illustration', size=32, out_px=32, seeds=1, lora=0,
                        bg_tol=38, style='BASE {prompt}', default_style_guide='game',
                        style_guides={'game': {'images': ['global.png'], 'brief': 'indigo and brass'},
                                      'hud': {'images': ['hud.png'], 'brief': 'cyan enamel'}},
                        targets={'tree|one': {'init': 'init.png', 'prompt': 'tree'},
                                 'frame|one': {'init': 'init.png', 'prompt': 'frame', 'style_guide': 'hud'},
                                 'icon|one': {'init': 'init.png', 'prompt': 'icon', 'style_guide': None}})
        (self.job / 'job.json').write_text(json.dumps(self.cfg), encoding='utf-8')

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    def mock_generate(self, command, check, stdout):
        output = Path(command[command.index('--out') + 1]); output.mkdir(parents=True, exist_ok=True)
        Image.new('RGBA', (32, 24), 'navy').save(output / 'raw.png')
        return None

    def fake_cutout(self, src, dst, *args):
        Image.open(src).save(dst)

    def test_scope_prompt_and_review_sheet(self):
        self.assertEqual(f.style_guide(self.cfg, 'tree|one')['name'], 'game')
        self.assertEqual(f.style_guide(self.cfg, 'frame|one')['name'], 'hud')
        self.assertIsNone(f.style_guide(self.cfg, 'icon|one'))
        calls = []
        def generate(command, check, stdout):
            calls.append(command)
            self.mock_generate(command, check, stdout)
        with mock.patch.object(f.subprocess, 'run', side_effect=generate), mock.patch.object(f, 'cutout', side_effect=self.fake_cutout):
            for key in self.cfg['targets']:
                f.generate(self.cfg, str(self.job), key, 1, 'init.png', .5, '')
        prompts = [c[c.index('--prompt') + 1] for c in calls]
        self.assertIn('Art direction: indigo and brass', prompts[0])
        self.assertIn('Art direction: cyan enamel', prompts[1])
        self.assertNotIn('Art direction:', prompts[2])
        first = json.loads((self.job / 'out/tree__one/log.jsonl').read_text().strip())
        self.assertEqual(first['style_guide']['images'], ['global.png'])
        self.assertNotIn('style_guide', json.loads((self.job / 'out/icon__one/log.jsonl').read_text().strip()))
        opened = []
        original_open = f.Image.open
        def track(path, *args, **kwargs):
            opened.append(str(path)); return original_open(path, *args, **kwargs)
        with mock.patch.object(f.Image, 'open', side_effect=track), contextlib.redirect_stdout(io.StringIO()):
            f.cmd_sheets(str(self.job))
        self.assertIn('global.png', opened)
        self.assertIn('hud.png', opened)
        self.assertTrue((self.job / 'sheets/sheet-01.png').is_file())

    def test_no_guide_backward_compatible_and_invalid_fails_closed(self):
        cfg = dict(self.cfg); cfg.pop('default_style_guide')
        self.assertIsNone(f.style_guide(cfg, 'tree|one'))
        cfg['default_style_guide'] = 'missing'
        with self.assertRaisesRegex(ValueError, 'unknown style guide'):
            f.style_guide(cfg, 'tree|one')
        cfg['default_style_guide'] = 'game'; cfg['style_guides'] = {'game': {'brief': 'dark blue', 'images': ['absent.png']}}
        with self.assertRaisesRegex(ValueError, 'missing style reference'):
            f.style_guide(cfg, 'tree|one')

    def test_adaptive_generation_uses_scoped_guide(self):
        adaptive_spec = importlib.util.spec_from_file_location('adaptive_style_test', HERE / 'adaptive_forge.py')
        adaptive = importlib.util.module_from_spec(adaptive_spec)
        adaptive_spec.loader.exec_module(adaptive)
        self.cfg['targets'] = {'frame|one': self.cfg['targets']['frame|one']}
        self.cfg['adaptive_history'] = 'history.json'
        (self.job / 'job.json').write_text(json.dumps(self.cfg), encoding='utf-8')
        picks = {'frame|one': {'path': 'init.png', 'score': 6.0, 'round': 1,
                               'final': False, 'note': 'Improve the rectangular silhouette.'}}
        (self.job / 'picks.json').write_text(json.dumps(picks), encoding='utf-8')
        adaptive.plan(self.job, 'hud', None, {})
        adaptive.apply(self.job)
        commands = []
        def generate(command, check, stdout):
            commands.append(command)
            self.mock_generate(command, check, stdout)
        with mock.patch.dict(sys.modules, {'forge_loop': f}), mock.patch.object(f.subprocess, 'run', side_effect=generate), mock.patch.object(f, 'cutout', side_effect=self.fake_cutout):
            adaptive.generate(self.job)
        self.assertIn('Art direction: cyan enamel', commands[0][commands[0].index('--prompt') + 1])
        candidate = self.job / 'out/frame__one/r2-s2007.png'
        adaptive.review(self.job, 'frame|one', str(candidate), 7.0, 'Shape improved but materials remain flat.')
        events = adaptive.finish(self.job)
        self.assertEqual(events[0]['method'], 'reference_redesign')
        self.assertEqual(events[0]['delta'], 1.0)
        self.assertEqual(json.loads((self.job / 'out/frame__one/log.jsonl').read_text().strip())['style_guide']['name'], 'hud')

    def test_approvals_and_prior_candidates_are_preserved(self):
        approved = {'tree|one': {'path': 'init.png'}}
        (self.job / 'approvals.json').write_text(json.dumps(approved), encoding='utf-8')
        folder = self.job / 'out/tree__one'; folder.mkdir(parents=True)
        prior = folder / 'r1-s1007.png'; prior.write_bytes(b'preserve me')
        (folder / 'r1.done').write_text('1')
        with mock.patch.object(f, 'generate') as generate:
            f.cmd_gen(str(self.job))
        self.assertNotIn('tree|one', [c.args[2] for c in generate.call_args_list])
        self.assertEqual(prior.read_bytes(), b'preserve me')
        self.assertEqual(json.loads((self.job / 'approvals.json').read_text()), approved)


if __name__ == '__main__':
    unittest.main()

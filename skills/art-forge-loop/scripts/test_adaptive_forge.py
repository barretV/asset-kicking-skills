import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('adaptive_forge', HERE / 'adaptive_forge.py')
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


class AdaptiveForgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.job = Path(self.tmp.name) / 'job'
        self.job.mkdir()
        self.reference = self.job / 'reference.png'; self.reference.write_bytes(b'ref')
        self.best = self.job / 'best.png'; self.best.write_bytes(b'best')
        self.history = self.job / 'custom-history.json'
        self.cfg = {'bar': 8.5, 'max_rounds': 5, 'seeds': 2, 'adaptive_history': str(self.history),
                    'targets': {'frame|main': {'init': str(self.reference)},
                                'frame|approved': {'init': str(self.reference)}}}
        self.picks = {k: {'path': str(self.best), 'score': 7.5, 'round': 4, 'final': False,
                          'note': 'Improve the rectangular silhouette.'} for k in self.cfg['targets']}
        a.save(self.job / 'job.json', self.cfg); a.save(self.job / 'picks.json', self.picks)
        self.approved = {'frame|approved': {'path': str(self.best)}}
        a.save(self.job / 'approvals.json', self.approved)
        self.previous_forge = sys.modules.get('forge_loop')

    def tearDown(self):
        if self.previous_forge is None:
            sys.modules.pop('forge_loop', None)
        else:
            sys.modules['forge_loop'] = self.previous_forge
        self.tmp.cleanup()

    def fake_forge(self):
        fake = types.ModuleType('forge_loop')
        fake.load = lambda job: (a.load(self.job / 'job.json', {}), a.load(self.job / 'picks.json', {}))
        def generate(cfg, job, key, rnd, init, denoise, note):
            folder = Path(job) / 'out' / a.slug(key); folder.mkdir(parents=True, exist_ok=True)
            for i in range(cfg['seeds']):
                (folder / f'r{rnd}-s{1000*rnd+17*i+7}.png').write_bytes(f'{init}:{denoise}:{i}'.encode())
            (folder / f'r{rnd}.done').write_text(str(cfg['seeds']))
        fake.generate = generate
        sys.modules['forge_loop'] = fake

    def test_full_cycle_history_and_owner_approval(self):
        state = a.plan(self.job, 'dark-carnival', None, {'frame|main': 'silhouette'})
        self.assertEqual(state['pending']['frame|main']['method'], 'reference_redesign')
        self.assertEqual(state['skipped']['frame|approved'], 'owner approved')
        self.assertEqual(state['history'], str(self.history.resolve()))
        a.apply(self.job); self.fake_forge(); a.generate(self.job)
        generated = a.files(self.job, 'frame|main', 5)
        snapshots = {p: p.read_bytes() for p in generated}
        a.generate(self.job)  # safe retry skips completed targets, doesn't overwrite
        self.assertEqual(snapshots, {p: p.read_bytes() for p in generated})
        a.review(self.job, 'frame|main', str(generated[0]), 8.1, 'Good shape but uneven edge.')
        with self.assertRaisesRegex(ValueError, 'review every'):
            a.finish(self.job)
        a.review(self.job, 'frame|main', str(generated[1]), 8.6, 'Distinct shape and crisp edge.')
        events = a.finish(self.job)
        self.assertEqual(events[0]['delta'], 1.1)
        self.assertEqual(a.load(self.job / 'picks.json', {})['frame|main']['path'], str(generated[1]).replace('\\', '/'))
        self.assertTrue(a.load(self.job / 'picks.json', {})['frame|main']['final'])
        self.assertEqual(a.load(self.job / 'approvals.json', {}), self.approved)
        self.assertEqual(len(a.load(self.history, {})['events']), 1)
        self.assertEqual(a.plan(self.job, 'dark-carnival', None, {})['pending'], {})

    def test_worse_candidates_keep_best_and_stop_at_five(self):
        a.plan(self.job, 'd', None, {}); a.apply(self.job); self.fake_forge(); a.generate(self.job)
        for p in a.files(self.job, 'frame|main', 5):
            a.review(self.job, 'frame|main', str(p), 6.0, 'Weak material and edge quality.')
        self.assertEqual(a.finish(self.job)[0]['delta'], -1.5)
        pick = a.load(self.job / 'picks.json', {})['frame|main']
        self.assertEqual(Path(pick['path']), self.best)
        self.assertTrue(pick['final'])

    def test_approval_during_generation_is_respected(self):
        a.plan(self.job, 'd', None, {}); a.apply(self.job)
        before = a.load(self.job / 'picks.json', {})['frame|main']
        approval = dict(self.approved, **{'frame|main': {'path': str(self.best)}})
        a.save(self.job / 'approvals.json', approval)
        self.fake_forge(); a.generate(self.job)
        self.assertFalse(a.files(self.job, 'frame|main', 5))
        a.finish(self.job)
        self.assertEqual(a.load(self.job / 'picks.json', {})['frame|main'], before)
        self.assertEqual(a.load(self.job / 'approvals.json', {}), approval)

    def test_partial_output_blocks_overwrite(self):
        a.plan(self.job, 'd', None, {}); a.apply(self.job)
        folder = self.job / 'out' / 'frame__main'; folder.mkdir(parents=True)
        candidate = folder / 'r5-s5007.png'; candidate.write_bytes(b'keep')
        self.fake_forge()
        with self.assertRaisesRegex(ValueError, 'partial existing'):
            a.generate(self.job)
        self.assertEqual(candidate.read_bytes(), b'keep')

    def test_exploration_and_direction_specific_learning(self):
        target = {'init': str(self.reference)}; pick = {'path': str(self.best)}
        events = [{'direction': 'd', 'defect': 'silhouette', 'method': 'reference_redesign', 'delta': .1}]
        self.assertEqual(a.choose('silhouette', target, pick, events, 'd')[0], 'material_polish')
        events += [{'direction': 'd', 'defect': 'silhouette', 'method': 'reference_redesign', 'delta': .1},
                   {'direction': 'd', 'defect': 'silhouette', 'method': 'material_polish', 'delta': .5},
                   {'direction': 'd', 'defect': 'silhouette', 'method': 'material_polish', 'delta': .4}]
        self.assertEqual(a.choose('silhouette', target, pick, events, 'd')[0], 'material_polish')
        self.assertEqual(a.choose('silhouette', target, pick, events, 'other')[0], 'reference_redesign')

    def test_corrupt_approvals_fail_closed_and_limit(self):
        (self.job / 'approvals.json').write_text('{')
        with self.assertRaises(json.JSONDecodeError): a.plan(self.job, 'd', None, {})
        a.save(self.job / 'approvals.json', self.approved)
        self.picks['frame|main']['round'] = 5
        a.save(self.job / 'picks.json', self.picks)
        self.assertEqual(a.plan(self.job, 'd', None, {})['skipped']['frame|main'], 'round limit reached')


if __name__ == '__main__':
    unittest.main()

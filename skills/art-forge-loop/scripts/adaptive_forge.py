#!/usr/bin/env python3
"""Adaptive, human-reviewed planning around the existing art forge.

Run from the game project root. For usage: python <skill>/scripts/adaptive_forge.py --help.
This tool never rates images or starts ComfyUI. GPU safety and judging are the
operator's responsibility. All candidate files and owner approvals are retained.
"""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

CAP = 5
METHODS = {
    'silhouette': [('reference_redesign', .66), ('material_polish', .45)],
    'material': [('material_polish', .45), ('reference_redesign', .66)],
    'angle': [('angle_reference', .55)],
    'cutout': [('cutout_reroll', .40)],
    'symbol': [('reference_redesign', .55), ('material_polish', .42)],
}
DEFAULT_HISTORY = 'work/forge/adaptive-history.json'


def load(path, default):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(value, f, indent=2, ensure_ascii=False)
            f.write('\n')
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def slug(key):
    return re.sub(r'[^A-Za-z0-9_.-]+', '__', key)


def approvals(job):
    # Malformed/half-written approvals must stop the operation, not be ignored.
    data = load(job / 'approvals.json', {})
    if not isinstance(data, dict):
        raise ValueError('approvals.json is not an object')
    return {k: v for k, v in data.items() if isinstance(v, dict) and v.get('path')}


def files(job, key, rnd):
    folder = job / 'out' / slug(key)
    return sorted(p for p in folder.glob(f'r{rnd}-s*.png')
                  if re.fullmatch(rf'r{rnd}-s\d+\.png', p.name))


def classify(note):
    text = note.lower()
    if any(s in text for s in ('wrong angle', 'wrong view', 'wrong camera', 'not a side', 'true side profile', 'incorrect perspective')):
        return 'angle'
    if any(s in text for s in ('silhouette', 'outline', 'notched ticket', 'shape', 'rectangular', 'pointed crest')):
        return 'silhouette'
    if any(s in text for s in ('halo', 'background residue', 'cutout', 'edge artifacts', 'stray pixels')):
        return 'cutout'
    if any(s in text for s in ('distorted symbol', 'inaccurate symbol', 'missing symbol', 'precise symbol')):
        return 'symbol'
    return 'material'


def choose(defect, target, pick, events, direction):
    best = pick.get('best', pick.get('path'))
    reference = target.get('init')
    available = []
    for method, denoise in METHODS[defect]:
        path = reference if method in ('reference_redesign', 'angle_reference') else best
        if path and Path(path).is_file():
            available.append((method, denoise, path))
    if not available:
        raise ValueError('no usable reference or best candidate')
    # A reference identical to the current best is not a distinct experiment.
    if len(available) > 1 and Path(available[0][2]).resolve() == Path(available[1][2]).resolve():
        available = [available[0]]
    relevant = [e for e in events if e.get('direction') == direction and e.get('defect') == defect]
    samples = {m: [e['delta'] for e in relevant if e.get('method') == m
                   and isinstance(e.get('delta'), (float, int)) and math.isfinite(e['delta'])]
               for m, _, _ in available}
    if len(available) > 1 and all(len(samples[m]) >= 2 for m, _, _ in available):
        selected = max(available, key=lambda x: sum(samples[x[0]]) / len(samples[x[0]]))
        reason = 'direction/defect reviewed mean delta: ' + ', '.join(
            f'{m}={sum(s)/len(s):+.2f} (n={len(s)})' for m, s in samples.items())
    elif len(available) > 1 and any(samples.values()):
        selected = min(available, key=lambda x: len(samples[x[0]]))
        reason = 'explore least-reviewed eligible method; evidence remains sparse'
    else:
        selected = available[0]
        reason = 'defect rule; no comparable direction-specific evidence'
    return (*selected, reason)


def history_path(job, cfg, override):
    val = override or os.environ.get('FORGE_ADAPTIVE_HISTORY') or cfg.get('adaptive_history') or DEFAULT_HISTORY
    return Path(val).resolve()


def plan(job, direction, history, defects):
    cfg = load(job / 'job.json', {})
    picks = load(job / 'picks.json', {})
    approved = approvals(job)
    old = load(job / 'adaptive.json', {})
    if old.get('pending'):
        raise ValueError('an adaptive plan is pending; finish it first')
    events = load(history_path(job, cfg, history), {}).get('events', [])
    pending, skipped = {}, {}
    unknown = set(defects) - set(cfg.get('targets', {}))
    if unknown:
        raise ValueError('unknown defect target(s): ' + ', '.join(sorted(unknown)))
    for key, target in cfg.get('targets', {}).items():
        p = picks.get(key)
        if key in approved:
            skipped[key] = 'owner approved'; continue
        if not p or p.get('final'):
            skipped[key] = 'no reviewed pick or already final'; continue
        if float(p.get('score', 0)) >= float(cfg.get('bar', 9.5)):
            skipped[key] = 'reviewed score meets bar'; continue
        rnd = int(p.get('round', 0)) + 1
        if rnd > min(CAP, int(cfg.get('max_rounds', CAP))):
            skipped[key] = 'round limit reached'; continue
        if files(job, key, rnd) or (job / 'out' / slug(key) / f'r{rnd}.done').exists():
            skipped[key] = 'round has existing outputs; refusing overwrite'; continue
        best = p.get('best', p.get('path'))
        if not best or not Path(best).is_file():
            skipped[key] = 'previous best missing'; continue
        defect = defects.get(key) or p.get('defect') or classify(p.get('note', ''))
        if defect not in METHODS:
            raise ValueError(f'{key}: unknown defect {defect!r}')
        try:
            method, denoise, source, reason = choose(defect, target, p, events, direction)
        except ValueError as exc:
            skipped[key] = str(exc); continue
        pending[key] = {'round': rnd, 'defect': defect, 'method': method, 'source': source,
                        'denoise': denoise, 'reason': reason, 'baseline_path': best,
                        'baseline_score': float(p['score']), 'note': p.get('note', ''), 'reviews': {}}
    state = {'direction': direction, 'history': str(history_path(job, cfg, history)),
             'created_at': datetime.now(timezone.utc).isoformat(), 'pending': pending,
             'skipped': skipped, 'applied': False}
    save(job / 'adaptive.json', state)
    return state


def apply(job):
    state = load(job / 'adaptive.json', {})
    if not state.get('pending') or state.get('applied'):
        raise ValueError('no unapplied adaptive plan')
    cfg, picks, approved = load(job / 'job.json', {}), load(job / 'picks.json', {}), approvals(job)
    for key, item in state['pending'].items():
        if key in approved:
            continue
        p, rnd = picks[key], item['round']
        current_best = p.get('best', p.get('path'))
        if (p.get('final') or int(p.get('round', 0)) + 1 != rnd or
                rnd > min(CAP, int(cfg.get('max_rounds', CAP))) or
                float(p['score']) != item['baseline_score'] or current_best != item['baseline_path']):
            raise ValueError(f'{key}: pick or round changed since planning')
        if files(job, key, rnd) or (job / 'out' / slug(key) / f'r{rnd}.done').exists():
            raise ValueError(f'{key}: round already has outputs; refusing overwrite')
        if not Path(item['source']).is_file():
            raise ValueError(f'{key}: reference missing')
        p.update(path=item['source'], best=item['baseline_path'], denoise=item['denoise'], note=item['note'])
    if approvals(job) != approved:
        raise ValueError('approvals changed; retry apply')
    save(job / 'picks.json', picks)
    state['applied'] = True
    save(job / 'adaptive.json', state)
    return state


def generate(job):
    state = load(job / 'adaptive.json', {})
    if not state.get('applied') or not state.get('pending'):
        raise ValueError('no applied adaptive plan')
    # Import the installed forge beside this script; no separate generator copy.
    import forge_loop as forge
    cfg, picks = forge.load(str(job))
    for key, item in state['pending'].items():
        if key in approvals(job):
            print(f'skip {key}: approved', flush=True); continue
        rnd = item['round']
        current = picks.get(key, {})
        if (current.get('final') or current.get('path') != item['source'] or
                int(current.get('round', 0)) + 1 != rnd or rnd > min(CAP, int(cfg['max_rounds']))):
            raise ValueError(f'{key}: planned pick or round changed')
        existing = files(job, key, rnd)
        marker = job / 'out' / slug(key) / f'r{rnd}.done'
        if existing or marker.exists():
            if marker.is_file() and len(existing) == int(cfg['seeds']) and int(marker.read_text().strip()) == len(existing):
                print(f'skip {key}: round already complete; preserving candidates', flush=True)
                continue
            raise ValueError(f'{key}: partial existing output; refusing overwrite')
        print(f'generate {key}: round {rnd}, {item["method"]}', flush=True)
        forge.generate(cfg, str(job), key, rnd, item['source'], item['denoise'], item['note'])
        result = files(job, key, rnd)
        marker = job / 'out' / slug(key) / f'r{rnd}.done'
        if len(result) != int(cfg['seeds']) or not marker.is_file() or int(marker.read_text().strip()) != len(result):
            raise ValueError(f'{key}: incomplete generation; existing files preserved for manual recovery')


def review(job, key, image, score, critique):
    state = load(job / 'adaptive.json', {})
    if not state.get('applied') or key not in state.get('pending', {}):
        raise ValueError('no applied plan for target')
    if key in approvals(job):
        raise ValueError('target is owner-approved; do not rejudge')
    item, path = state['pending'][key], Path(image)
    if not path.is_file() or path.resolve() not in {p.resolve() for p in files(job, key, item['round'])}:
        raise ValueError('image is not a candidate from planned target and round')
    if not math.isfinite(score) or not 0 <= score <= 10 or len(critique.strip()) < 12:
        raise ValueError('score must be 0–10 and critique specific')
    item['reviews'][path.name] = {'path': str(path).replace('\\', '/'), 'score': score, 'critique': critique.strip()}
    save(job / 'adaptive.json', state)


def finish(job):
    state = load(job / 'adaptive.json', {})
    if not state.get('applied') or not state.get('pending'):
        raise ValueError('no applied plan to finish')
    cfg, picks = load(job / 'job.json', {}), load(job / 'picks.json', {})
    scores, approved = load(job / 'scores.json', {}), approvals(job)
    history_file = Path(state['history'])
    history = load(history_file, {'events': []})
    events = []
    for key, item in state['pending'].items():
        if key in approved:
            continue
        rnd = item['round']
        marker = job / 'out' / slug(key) / f'r{rnd}.done'
        found = files(job, key, rnd)
        if rnd > min(CAP, int(cfg.get('max_rounds', CAP))):
            raise ValueError(f'{key}: round limit changed while reviewing')
        if not marker.is_file() or len(found) != int(cfg.get('seeds', 2)) or int(marker.read_text().strip()) != len(found):
            raise ValueError(f'{key}: generation incomplete; files preserved')
        if set(item['reviews']) != {p.name for p in found}:
            raise ValueError(f'{key}: review every candidate before finishing')
        current = picks[key]
        if (int(current.get('round', 0)) + 1 != rnd or current.get('path') != item['source'] or
                current.get('best') != item['baseline_path'] or float(current['score']) != item['baseline_score']):
            raise ValueError(f'{key}: pick changed while reviewing')
        reviewed = list(item['reviews'].values())
        new = max(reviewed, key=lambda r: r['score'])
        keep_new = new['score'] > item['baseline_score']
        chosen = new['path'] if keep_new else item['baseline_path']
        score = new['score'] if keep_new else item['baseline_score']
        current.update(path=chosen, score=score, round=rnd,
                       final=score >= float(cfg.get('bar', 9.5)) or rnd >= min(CAP, int(cfg.get('max_rounds', CAP))),
                       note=new['critique'] if keep_new else item['note'])
        current.pop('best', None)
        scores.setdefault(key, {}).update({Path(r['path']).stem: r['score'] for r in reviewed})
        events.append({'id': f'{job.resolve().as_posix()}:{key}:r{rnd}', 'direction': state['direction'],
                       'target': key, 'round': rnd, 'defect': item['defect'], 'method': item['method'],
                       'source': item['source'], 'denoise': item['denoise'], 'baseline': item['baseline_score'],
                       'candidate_best': new['score'], 'delta': round(new['score'] - item['baseline_score'], 3),
                       'kept': chosen, 'reviews': reviewed})
    if approvals(job) != approved:
        raise ValueError('approvals changed during review; retry finish')
    existing = {e['id'] for e in history['events']}
    history['events'].extend(e for e in events if e['id'] not in existing)
    save(job / 'picks.json', picks)
    save(job / 'scores.json', scores)
    save(history_file, history)
    state['completed'] = list(state['pending'])
    state['pending'] = {}
    state['applied'] = False
    save(job / 'adaptive.json', state)
    return events


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('job', type=Path, help='job folder; image paths resolve from current project root')
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('plan'); q.add_argument('--direction', required=True)
    q.add_argument('--history', help='history JSON path; overrides FORGE_ADAPTIVE_HISTORY and job adaptive_history')
    q.add_argument('--defect', action='append', default=[], metavar='TARGET=TYPE', help='explicit defect: silhouette, material, angle, cutout, symbol')
    sub.add_parser('apply'); sub.add_parser('generate')
    q = sub.add_parser('review'); q.add_argument('target'); q.add_argument('image'); q.add_argument('score', type=float); q.add_argument('critique')
    sub.add_parser('finish')
    args = p.parse_args()
    try:
        if args.command == 'plan':
            defects = {}
            for entry in args.defect:
                if '=' not in entry:
                    raise ValueError('--defect must be TARGET=TYPE')
                key, value = entry.rsplit('=', 1)
                defects[key] = value
            result = plan(args.job, args.direction, args.history, defects)
        elif args.command == 'apply': result = apply(args.job)
        elif args.command == 'generate': result = generate(args.job)
        elif args.command == 'review': result = review(args.job, args.target, args.image, args.score, args.critique)
        else: result = finish(args.job)
        if result is not None:
            print(json.dumps(result, indent=2))
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f'adaptive forge: {exc}', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()

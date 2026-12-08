#!/usr/bin/env python3
"""Validate a Penguin episode's script contract and local files. No media mutation."""
import argparse
import json
import re
from pathlib import Path
import sys


def validate(repo, episode, clips=False, *, workspace='workspace'):
    import jsonschema
    repo = repo.resolve()
    episode = episode.resolve()
    errors = []
    if not episode.is_relative_to((repo / workspace).resolve()):
        return ['Episode must be inside repository workspace']
    schema = json.loads((Path(__file__).resolve().parent.parent / 'references/script.schema.json').read_text(encoding='utf-8'))
    data = json.loads((episode / 'script.json').read_text(encoding='utf-8-sig'))
    jsonschema.Draft202012Validator.check_schema(schema)
    for err in jsonschema.Draft202012Validator(schema).iter_errors(data):
        errors.append(f'{err.json_path}: {err.message}')
    if errors:
        return errors
    if data['episode_id'] != episode.name:
        errors.append('episode_id does not match folder name')
    ev = [e['id'] for e in data['evidence']]
    if len(ev) != len(set(ev)):
        errors.append('Duplicate evidence IDs')
    used = set()
    total = 0
    def check_path(p, folder, required=True):
        raw = Path(p)
        resolved = (repo / raw).resolve()
        if raw.is_absolute() or '..' in raw.parts or not resolved.is_relative_to(folder.resolve()):
            errors.append(f'Invalid path: {p}')
        elif required and (not resolved.is_file() or resolved.stat().st_size == 0):
            errors.append(f'Missing/empty file: {p}')
    for i,s in enumerate(data['scenes'],1):
        sid = f'scene_{i:02d}'
        if s['scene_id'] != sid:
            errors.append(f'Expected {sid}, got {s["scene_id"]}')
        total += s['target_duration_s']
        used.update(s['evidence_ids'])
        if set(s['evidence_ids']) - set(ev):
            errors.append(f'{sid}: unknown evidence ID')
        check_path(s['background_path'],repo / 'assets/backgrounds')
        if Path(s['background_path']).name[:2] != s['background_id'][2:]:
            errors.append(f'{sid}: background ID / filename prefix mismatch')
        if bool(s['character_path']) != bool(s['character_id']):
            errors.append(f'{sid}: character ID and path must both be null or both present')
        if s['character_path']:
            check_path(s['character_path'],repo / 'assets/character')
            if s['character_id'] and Path(s['character_path']).name[:2] != s['character_id'][2:]:
                errors.append(f'{sid}: character ID / filename prefix mismatch')
        elif s['beak_motion']:
            errors.append(f'{sid}: cannot animate beak without character')
        if s['cover_path']:
            check_path(s['cover_path'],repo)
        expected=(episode / 'clips' / f'{sid}.mp4').relative_to(repo).as_posix()
        if s['clip_path'] != expected:
            errors.append(f'{sid}: clip_path must be {expected}')
        check_path(s['clip_path'],episode / 'clips',clips)
        if data['muse_clip_duration_s'] is not None and s['target_duration_s'] > data['muse_clip_duration_s'] + 0.05:
            errors.append(f'{sid}: planned shot exceeds confirmed Muse duration; split or revise plan')
    if not used:
        errors.append('No scene links to book evidence')
    normalize=lambda t: re.sub(r'\s+',' ',t).strip()
    if normalize(' '.join(s['narration'] for s in data['scenes'])) != normalize(data['full_narration']):
        errors.append('Scene narration differs from full_narration')
    if abs(total - data['target_duration_s']) > 0.1:
        errors.append(f'Planned scene durations sum to {total:.3f}s, not {data["target_duration_s"]}s')
    return errors


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo',type=Path,default=Path('.'))
    parser.add_argument('--episode',type=Path,required=True)
    parser.add_argument('--clips',action='store_true',help='Also require nonempty clip files (not decode verification)')
    args=parser.parse_args()
    try:
        episode=args.episode if args.episode.is_absolute() else args.repo / args.episode
        errors=validate(args.repo,episode,args.clips)
    except (OSError,ValueError,ImportError) as exc:
        errors=[str(exc)]
    if errors:
        print('\n'.join('FAIL: '+e for e in errors),file=sys.stderr)
        return 1
    print('PASS: script structure, references, planned duration and requested file checks. Media/evidence QA still required.')
    return 0

if __name__=='__main__':
    raise SystemExit(main())

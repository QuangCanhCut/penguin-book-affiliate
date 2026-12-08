#!/usr/bin/env python3
"""Validate a Penguin episode contract (MODE A script-first or MODE B audio-first) and local files. No media mutation."""
import argparse
import json
import re
from pathlib import Path
import sys


def _check_path(repo: Path, p: str, folder: Path, errors: list[str], required: bool = True) -> None:
    raw = Path(p)
    resolved = (repo / raw).resolve()
    if raw.is_absolute() or '..' in raw.parts or not resolved.is_relative_to(folder.resolve()):
        errors.append(f'Invalid path: {p}')
    elif required and (not resolved.is_file() or resolved.stat().st_size == 0):
        errors.append(f'Missing/empty file: {p}')


def _validate_script_first(repo: Path, episode: Path, clips: bool, jsonschema) -> list[str]:
    errors = []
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
    for i, s in enumerate(data['scenes'], 1):
        sid = f'scene_{i:02d}'
        if s['scene_id'] != sid:
            errors.append(f'Expected {sid}, got {s["scene_id"]}')
        total += s['target_duration_s']
        used.update(s['evidence_ids'])
        if set(s['evidence_ids']) - set(ev):
            errors.append(f'{sid}: unknown evidence ID')
        _check_path(repo, s['background_path'], repo / 'assets/backgrounds', errors)
        if Path(s['background_path']).name[:2] != s['background_id'][2:]:
            errors.append(f'{sid}: background ID / filename prefix mismatch')
        if bool(s['character_path']) != bool(s['character_id']):
            errors.append(f'{sid}: character ID and path must both be null or both present')
        if s['character_path']:
            _check_path(repo, s['character_path'], repo / 'assets/character', errors)
            if s['character_id'] and Path(s['character_path']).name[:2] != s['character_id'][2:]:
                errors.append(f'{sid}: character ID / filename prefix mismatch')
        elif s['beak_motion']:
            errors.append(f'{sid}: cannot animate beak without character')
        if s['cover_path']:
            _check_path(repo, s['cover_path'], repo, errors)
        expected = (episode / 'clips' / f'{sid}.mp4').relative_to(repo).as_posix()
        if s['clip_path'] != expected:
            errors.append(f'{sid}: clip_path must be {expected}')
        _check_path(repo, s['clip_path'], episode / 'clips', errors, clips)
        if data['muse_clip_duration_s'] is not None and s['target_duration_s'] > data['muse_clip_duration_s'] + 0.05:
            errors.append(f'{sid}: planned shot exceeds confirmed Muse duration; split or revise plan')
    if not used:
        errors.append('No scene links to book evidence')
    normalize = lambda t: re.sub(r'\s+', ' ', t).strip()
    if normalize(' '.join(s['narration'] for s in data['scenes'])) != normalize(data['full_narration']):
        errors.append('Scene narration differs from full_narration')
    if abs(total - data['target_duration_s']) > 0.1:
        errors.append(f'Planned scene durations sum to {total:.3f}s, not {data["target_duration_s"]}s')
    return errors


def _validate_audio_first(repo: Path, episode: Path, clips: bool, jsonschema) -> list[str]:
    errors = []
    schema = json.loads((Path(__file__).resolve().parent.parent / 'references/scene_plan.schema.json').read_text(encoding='utf-8'))
    data = json.loads((episode / 'scene_plan.json').read_text(encoding='utf-8-sig'))
    jsonschema.Draft202012Validator.check_schema(schema)
    for err in jsonschema.Draft202012Validator(schema).iter_errors(data):
        errors.append(f'{err.json_path}: {err.message}')
    if errors:
        return errors
    if data['episode_id'] != episode.name:
        errors.append('episode_id does not match folder name')
    if data['project_slug'] != episode.parent.name:
        errors.append('project_slug does not match parent folder name')
    source_audio = data['source_audio']
    _check_path(repo, source_audio['path'], repo, errors, required=True)

    cursor = 0.0
    for i, s in enumerate(data['scenes'], 1):
        sid = f'scene_{i:02d}'
        if s['scene_id'] != sid:
            errors.append(f'Expected {sid}, got {s["scene_id"]}')
        start_s, end_s, dur_s = s['start_s'], s['end_s'], s['required_duration_s']
        if i == 1 and abs(start_s) > 0.05:
            errors.append(f'{sid}: first scene must start at 0.0s (got {start_s})')
        elif i > 1 and abs(start_s - cursor) > 0.05:
            errors.append(f'{sid}: start_s ({start_s:.3f}) is not contiguous with previous end_s ({cursor:.3f})')
        if end_s <= start_s:
            errors.append(f'{sid}: end_s ({end_s}) must exceed start_s ({start_s})')
        if abs((end_s - start_s) - dur_s) > 0.05:
            errors.append(f'{sid}: end_s - start_s ({end_s - start_s:.3f}s) differs from required_duration_s ({dur_s:.3f}s)')
        cursor = end_s

        _check_path(repo, s['background_path'], repo / 'assets/backgrounds', errors)
        if Path(s['background_path']).name[:2] != s['background_id'][2:]:
            errors.append(f'{sid}: background ID / filename prefix mismatch')
        if s['background_path'] not in s['reference_assets']:
            errors.append(f'{sid}: reference_assets must include background_path')
        if bool(s['character_path']) != bool(s['character_id']):
            errors.append(f'{sid}: character ID and path must both be null or both present')
        if s['character_path']:
            _check_path(repo, s['character_path'], repo / 'assets/character', errors)
            if Path(s['character_path']).name[:2] != s['character_id'][2:]:
                errors.append(f'{sid}: character ID / filename prefix mismatch')
            if s['character_path'] not in s['reference_assets']:
                errors.append(f'{sid}: reference_assets must include character_path')
        for ref_path in s['reference_assets']:
            _check_path(repo, ref_path, repo, errors, required=True)
        expected = (episode / 'clips' / f'{sid}.mp4').relative_to(repo).as_posix()
        if s['clip_path'] != expected:
            errors.append(f'{sid}: clip_path must be {expected}')
        _check_path(repo, s['clip_path'], episode / 'clips', errors, clips)
        if data['muse_clip_duration_s'] is not None and dur_s > data['muse_clip_duration_s'] + 0.05:
            errors.append(f'{sid}: planned shot exceeds confirmed Muse duration; split or revise plan')

    if abs(cursor - source_audio['duration_s']) > 0.1:
        errors.append(f'Scenes end at {cursor:.3f}s, which differs from source_audio.duration_s ({source_audio["duration_s"]:.3f}s)')
    return errors


def validate(repo, episode, clips=False, *, workspace='workspace', mode='auto'):
    import jsonschema
    repo = repo.resolve()
    episode = episode.resolve()
    if not episode.is_relative_to((repo / workspace).resolve()):
        return ['Episode must be inside repository workspace']
    if mode == 'auto':
        if (episode / 'scene_plan.json').is_file():
            mode = 'audio_first'
        elif (episode / 'script.json').is_file():
            mode = 'script_first'
        else:
            return ['Neither script.json (MODE A) nor scene_plan.json (MODE B) found in episode folder']
    if mode == 'audio_first':
        return _validate_audio_first(repo, episode, clips, jsonschema)
    if mode == 'script_first':
        return _validate_script_first(repo, episode, clips, jsonschema)
    return [f'Unsupported validation mode: {mode}']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path('.'))
    parser.add_argument('--episode', type=Path, required=True)
    parser.add_argument('--clips', action='store_true', help='Also require nonempty clip files (not decode verification)')
    parser.add_argument('--mode', choices=('auto', 'script_first', 'audio_first'), default='auto',
                        help='Validation contract mode (auto detects scene_plan.json vs script.json)')
    args = parser.parse_args()
    try:
        episode = args.episode if args.episode.is_absolute() else args.repo / args.episode
        errors = validate(args.repo, episode, args.clips, mode=args.mode)
    except (OSError, ValueError, ImportError) as exc:
        errors = [str(exc)]
    if errors:
        print('\n'.join('FAIL: ' + e for e in errors), file=sys.stderr)
        return 1
    print('PASS: episode contract, references, planned duration and requested file checks. Media/evidence QA still required.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

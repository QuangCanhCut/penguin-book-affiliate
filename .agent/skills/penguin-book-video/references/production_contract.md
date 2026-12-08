# Production contract and resume

Use one book folder with independent numbered episodes. The repository is external to the skill; don't duplicate its assets. Use local paths with `/` separators, never absolute paths in JSON. Resolve paths against repo root, reject path traversal. All episode metadata UTF-8.

```
workspace/<book_slug>/episode_001/
  book_analysis.md
  script.md
  script.json
  storyboard.md
  muse_prompts.md
  edit_plan.json
  publishing.md
  production_state.json
  qc_report.md                 # after post-production
  keyframes/                   # optional reference composites/cover
  clips/scene_01.mp4           # user returns from Muse
  audio/voiceover.mp3          # or approved external audio
  subtitles/subtitles.srt
  subtitles/subtitles.ass      # if using ASS
  renders/draft.mp4
output_videos/<book_slug>/episode_001_final.mp4
```

`script.json` must validate against [script.schema.json](script.schema.json). It is canonical for narration, scene IDs and prompts; planned scene durations must sum to the target duration before post-production transitions, and each scene uses one clip. `muse_clip_duration_s` is a confirmed maximum or null; `reference_mode` is unknown/single/multiple. Set B-roll character ID and path to null; include at least one source-linked scene; render readable Markdown from its contents, keeping IDs and text in sync. `edit_plan.json`: object with `schema_version: 1`, `script_revision`, `voice` (provider, voice_id, path or null, duration_s or null), `music` (path or null, gain, ducking, rights), `timeline` array (scene_id, clip_path relative repo, source_in_s, source_out_s or null, start_s, end_s, transition_in, overlap_s, speed, ambience/SFX paths and gain, caption placement, cover overlay), `timing_status` (`estimated` or `measured`), `export` (width=1080,height=1920,fps=30,format=mp4). Recompute from actual voice durations and media, not guessed Muse duration. For first scene overlap=0; for next scene start=previous end-overlap. End-start is displayed length; validate source duration and speed/hold separately. Keep actual edit decisions here rather than overwriting the original Muse target length. Explicitly record missing assets and fallbacks.

`production_state.json` fields: `schema_version`, `book_slug`, `episode_id`, `mode` (fast|quality), `status`, `script_revision` (positive integer), `approved_script_revision` and `approved_prompt_revision` (integer or null), `expected_clips` (scene IDs), `received_clips` (scene IDs actually checked), `blockers` (strings), `updated_at` (ISO8601), `final_path` (null until promoted). Record clip provenance/revision mapping in `clip_manifest.json` upon import (scene_id, path, script_revision, sha256, duration_s, review status); ask if provenance is ambiguous. Save after every checkpoint using atomic temp + rename. Never mark an approval on behalf of user in quality mode. Fast mode can set approval revisions as workflow auto-acceptance; log approval type.

States: `awaiting_source` → `awaiting_topic` (skip if topic supplied) → `awaiting_script_approval` (quality only) → `awaiting_prompt_approval` (quality only) → `awaiting_muse_clips` → `needs_clips` (if insufficient/invalid) or `editing` → `awaiting_final_approval` (quality only) → `complete`. `blocked` can represent tool/rights/source failure; store previous checkpoint and exact recovery instruction. Do not rely on conversational memory alone. No background work or automatic publishing. Explicitly hand off to user when manual action is necessary.

## MODE B (Audio-first) Contract Extensions

When `production_state.json` sets `"production_mode": "audio_first"` (instead of default `"script_first"`):

```
workspace/<project_slug>/episode_001/
  audio_analysis.json          # Stage 1 measured acoustics/transcript + inferred cuts
  transcript.srt               # Written only when measured timed segments exist
  emotional_arc.json           # Segment energy/mood progression
  storyboard.md                # Visual storytelling & metaphors
  scene_plan.json              # Canonical MODE B plan (validated by scene_plan.schema.json)
  muse_prompts.md              # Ordered Image + Video English prompts & upload assets
  edit_timeline.json           # Generated in Stage 5 from master audio + probed clips
  quality_report.md            # Generated in Stage 5 QC
  production_state.json
  clips/scene_01.mp4 ...
  audio/master_audio.wav       # Lossless stereo master prepared from source sound
  audio/master_timings.json    # Master clock timings & transcript cues
  subtitles/subtitles.srt, subtitles.ass
  renders/draft.mp4
output_videos/<project_slug>/episode_001/final_video.mp4
```

- `scene_plan.json` must validate against [scene_plan.schema.json](scene_plan.schema.json) (`validate_episode.py --mode audio_first`).
- MODE B states add `awaiting_audio`, `awaiting_audio_analysis`, `awaiting_storyboard_approval`, then converge on `awaiting_prompt_approval` → `awaiting_muse_clips` → `needs_clips`/`editing` → `awaiting_final_approval` → `complete`.
- In MODE B, `edit_plan.json` is optional (synthesized cleanly from `scene_plan.json` if omitted), `source_audio` is the master timeline (no TTS voiceover, no speed/tempo changes), and Muse clip audio is muted by default (`mute_generated_audio: true`).

On narration or scene change increment script_revision; invalidate downstream prompt approval and timeline/audio/subtitle/draft/final validity as relevant. Preserve previous files with revision suffix/archive; mark clips affected by changed visuals as stale, and reuse only if verified still compatible and recorded. Never silently overwrite approved outputs. Post-production can resume only with consistent current revisions and validated clip manifest.

Run from repository root (PowerShell or bash):
```
python .agent/skills/penguin-book-video/scripts/validate_episode.py --repo . --episode workspace/<book_slug>/episode_001
```
Install `jsonschema` in project virtual environment if needed (with permission). Add `--clips` for existence checks after the manual handoff; this checks files, not codec/decode quality. Use ffprobe/visual QA separately. Validator is intentionally limited to structural and file checks; it does not prove book accuracy, licensing, image quality or correct synchronization.

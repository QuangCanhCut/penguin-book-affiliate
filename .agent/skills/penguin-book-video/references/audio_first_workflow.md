# MODE B — Audio-first Storytelling Workflow

Use MODE B when the user provides an existing sound file (`.mp3`, `.wav`, `.m4a`, `.flac`, `.aac`, `.ogg`, `.opus`, `.aiff`) — containing spoken dialogue/monologue and/or background music — to produce vertical 9:16 motivational, emotional storytelling, self-improvement, psychology, or healing videos with the Penguin mascot for channel growth (views, retention, shares, followers).

Single source of truth for character identity and visual assets:
- Read [character_bible.md](character_bible.md) and [asset_catalog.md](asset_catalog.md) before visual planning. Never invent new `CHxx`/`BGxx` IDs or redesign the mascot.
- Read [muse_prompt_template.md](muse_prompt_template.md) for prompt formatting and Muse AI safety rules.
- **Original sound is the master clock.** Never regenerate voiceover, never alter original sound speed/tempo unless explicitly asked, and remind the user to verify commercial/TikTok usage rights for the sound before posting.

---

## Stage 1 — Audio Intelligence

1. **Run local audio analysis first** (no paid APIs, no guessing):
   ```powershell
   & ./.venv/Scripts/python.exe scripts/00_analyze_audio.py --project <project_slug> --episode episode_001 --audio <path_to_sound>
   ```
   Optional flags:
   - `--transcript-path <file.srt|file.json|file.txt>` if the user already has a transcript/SRT.
   - `--language vi` (or `en`, etc.), `--whisper-model small`, `--muse-max-s <seconds>`, `--review-mode quality|fast`.
2. **Outputs produced in `workspace/<project_slug>/<episode_id>/`:**
   - `audio_analysis.json` — strictly separated into `measured` (duration, sample rate, channels, loudness, silences, RMS energy curve, climax/buildup windows, optional `librosa` BPM/beats, and ASR transcript/word timestamps) vs `inferred` (candidate cut points, suggested scene windows, key lines).
   - `emotional_arc.json` — segment-by-segment `measured_signals` alongside `inferred_interpretation` (refine the interpretive notes in Stage 2 without altering measured numbers).
   - `transcript.srt` — written **only** when measured timed segments exist (from local `faster-whisper`/`whisper` or user-supplied `.srt`/`.json`).
3. **Strict Anti-Fabrication Rule:**
   - If local ASR (`faster-whisper` / `openai-whisper`) is not installed and no timed transcript was supplied (`transcript.status` is `unavailable` or `supplied_text_untimed`), **do NOT invent transcript text, timestamps, or BPM**. Report the gap clearly (`awaiting_audio_analysis`), and ask the user either to install `requirements-audio.txt` (`pip install -r requirements-audio.txt`) or to supply `--transcript-path <.srt/.json>` or confirm instrumental-only pacing.
4. **Distinguish Measured vs Inferred:**
   - Summarize for the user: exact measured duration, loudness, silence gaps, energy peaks/buildups, tempo status (`measured_librosa` vs `unavailable_install_librosa`), transcript status, key spoken lines, and recommended scene cut windows.

---

## Stage 2 — Visual Storytelling

Using `audio_analysis.json`, `transcript.srt`, and `emotional_arc.json`:

1. **Refine `emotional_arc.json`:** Update `inferred_interpretation` (`emotion`, `narrative_role`, `key_lines`, `visual_pacing_note`) based on language, subtext, emotional shifts, and musical dynamics while keeping `measured_signals` untouched.
2. **Visual Metaphor Design (Not Literal Illustration):**
   - Translate abstract concepts (burnout, anxiety, quiet resilience, letting go, small progress) into concrete visual metaphors using the Penguin mascot and `BG01`–`BG10` (e.g., rain outside `BG01` window -> warm morning light in `BG05` or open horizon in `BG06`/`BG09`).
   - Build a **strong 0–3s visual hook** synced to the opening beat/line.
   - Synchronize emotional progression and visual climax with the sound's buildup and peak.
3. **No Forced Sales/Books:**
   - Do **not** insert book covers, product pitches, or affiliate CTAs unless the user explicitly asks (`book_promotion_enabled: false` by default).
4. **Dynamic Scene Count & Duration:**
   - Do **not** force a fixed number of scenes. Derive scene count and exact `[start_s, end_s]` windows from the audio timeline, silence/phrase boundaries, energy transitions, retention pacing (typically 3–8s per shot), and Muse AI clip duration limits (`muse_clip_duration_s`).
   - All scenes must contiguously cover `[0.0, source_audio.duration_s]`.

---

## Stage 3 — Muse AI Prompt Engineering

1. Write `storyboard.md`, `scene_plan.json` (validating against [scene_plan.schema.json](scene_plan.schema.json)), and `muse_prompts.md`.
2. Every scene (`scene_01`, `scene_02`, …) in `scene_plan.json` and `muse_prompts.md` MUST include:
   - `scene_id`, `start_s`, `end_s`, `required_duration_s`, `phase`
   - `audio_segment` (`transcript_text`, `is_speech`, `audio_energy`, `music_cue`, `key_line`)
   - `emotional_objective` & `visual_concept`
   - `character_id` (`CH01`–`CH08` or `null` for B-roll), `character_path`, `character_expression`, `character_action`
   - `background_id` (`BG01`–`BG10`), `background_path`, `environment`, `lighting_and_palette`
   - `reference_assets` (exact repo-relative list of images to upload to Muse AI)
   - `shot` (`wide|medium|close|detail`), `camera_angle`, `camera_movement`
   - `start_frame_requirement` & `end_frame_requirement` (for smooth continuity across cuts)
   - `image_prompt_en` (complete copyable English image/start-frame prompt)
   - `video_prompt_en` (complete copyable English image-to-video / video generation prompt)
   - `negative_constraints_en` (consistent negative prompt/constraints tailored to Muse AI)
   - `transition_in`, `transition_out` (`cut|crossfade|fadeblack`), `overlap_s`
   - `muse_instructions_vi` (step-by-step Vietnamese instructions for generating the clip in Muse AI)
   - `sfx_optional`, `mute_generated_audio` (`true` by default; never ask Muse AI to generate dialogue or music unless user explicitly agrees)
   - `clip_path` (`workspace/<project_slug>/<episode_id>/clips/scene_XX.mp4`)
3. **Prompt Quality Rules:**
   - Prioritize character identity consistency (`character_bible.md`), subtle natural motion, and emotional readability over complex camera moves.
   - Make every English prompt 100% self-contained and copy-paste ready (user must not have to invent missing details).
   - Never fabricate Muse API automation or claim unverified Muse features.
4. Validate contract before handoff:
   ```powershell
   & ./.venv/Scripts/python.exe .agent/skills/penguin-book-video/scripts/validate_episode.py --repo . --episode workspace/<project_slug>/<episode_id> --mode audio_first
   ```

---

## Stage 4 — Human-in-the-loop Generation Checkpoint

1. Present/save:
   - `storyboard.md`
   - `muse_prompts.md` (all scenes in exact `scene_01..scene_NN` order with exact upload assets)
   - Clear naming & destination instructions: save each clip as `workspace/<project_slug>/<episode_id>/clips/scene_01.mp4`, `scene_02.mp4`, … (one `.mp4` per scene).
   - **Regeneration Criteria Checklist** so the user knows when to accept vs regenerate a Muse clip:
     - **Accept if:** Penguin silhouette, cream cable-knit turtleneck, dark round glasses, cream facial patches, and orange beak/feet match `CH01`–`CH08`; background/lighting matches `BGxx`; 1 primary natural motion without morphing; subjects stay clear of bottom/right TikTok UI zone; duration >= `required_duration_s` (or within `min_speed: 0.85` / `max_hold_s: 0.35` tolerance).
     - **Regenerate if:** Extra limbs/fingers, missing or distorted glasses, sweater pattern/color drift, severe flicker/warping, unintended text/watermarks generated inside frame, abrupt jump-cut inside clip, or duration too short for the audio slot.
2. Update `production_state.json`:
   - Quality Mode: stop at `awaiting_prompt_approval` (then `awaiting_muse_clips` after user confirms prompts and `approved_prompt_revision = plan_revision`).
   - Fast Mode: record `approved_prompt_revision = plan_revision` and stop at `awaiting_muse_clips`.
3. **Hard Stop:** Do NOT proceed to Stage 5 until the user provides the generated Muse clips in `clips/`.

---

## Stage 5 — Automated Post-Production

Once the user confirms clips are placed in `clips/`:

1. **Validate contract & clips:**
   ```powershell
   & ./.venv/Scripts/python.exe .agent/skills/penguin-book-video/scripts/validate_episode.py --repo . --episode workspace/<project_slug>/<episode_id> --mode audio_first --clips
   ```
2. **Run the repository post-production engine** (never rebuild FFmpeg scripts manually):
   - Preview (540×960):
     ```powershell
     & ./.venv/Scripts/python.exe scripts/run_pipeline.py --project <project_slug> --episode <episode_id> --stage post-production --preview --confirm-clips --resume
     ```
   - Full Draft (1080×1920, 30 FPS):
     ```powershell
     & ./.venv/Scripts/python.exe scripts/run_pipeline.py --project <project_slug> --episode <episode_id> --stage post-production --confirm-clips --resume
     ```
   What the engine executes automatically for MODE B:
   - `check-assets` → `probe-clips` (checks duration, resolution, FPS, VFR, decode, extracts `previews/clips/*.png`) → `prepare-audio` (exports untouched `audio/master_audio.wav` + `audio/master_timings.json`) → `timeline` (builds `edit_timeline.json` aligned to master sound; trims/slows/holds safely; mutes Muse audio by default) → `subtitles` (burns styled Vietnamese ASS + writes SRT synced to `transcript.srt`/`audio_analysis.json`) → `mix-audio` (preserves master sound dynamics; optional approved SFX only) → `render` (`renders/preview.mp4` or `renders/draft.mp4`) → `qc` (`qc_report.json` + `quality_report.md` + `previews/draft/*.png`).
3. **Review & Export:**
   - Review `renders/draft.mp4`, `previews/draft/*.png`, and `quality_report.md`.
   - Remind user to verify copyright/usage rights for the original sound before posting to TikTok.
   - Export after approval (`review_id` from `qc_report.json`):
     ```powershell
     & ./.venv/Scripts/python.exe scripts/run_pipeline.py --project <project_slug> --episode <episode_id> --stage export --approve-final --review-id <review_id>
     ```
     (Or `--reviewed` in Fast Mode). Final output: `output_videos/<project_slug>/<episode_id>/final_video.mp4` + `quality_report.md`.

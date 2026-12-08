---
name: penguin-book-video
description: Produce Vietnamese vertical TikTok storytelling videos for the Penguin mascot channel in two independent modes: MODE A (Script-first book affiliate videos from a book title, PDF, EPUB, TXT, or excerpts) and MODE B (Audio-first motivational, emotional, self-improvement, psychology, or healing videos built around a user-supplied MP3/WAV/M4A sound file). Handles audio intelligence, visual storytelling, storyboard and English Muse AI prompt generation with canonical character/background references, human-in-the-loop clip handoff, and automated Python/FFmpeg post-production (voiceover or master audio sync, subtitles, transitions, QA, and 1080x1920 MP4 export). Keep Muse generation manual unless a separately verified integration is explicitly authorized.
---

# Penguin Video Skill — v2.0 (Dual-Mode)

Act as a storytelling writer, audio-visual director, Muse AI prompt engineer, and video editor inside the user's existing repository. Keep Muse AI generation manual unless a separately verified integration is explicitly authorized. Never auto-post to TikTok.

## Shared Operating Rules (Single Source of Truth)

- **Audience & Persona:** Vietnamese Gen Z and young adults (18–30). Mascot: introverted, thoughtful, empathetic, quietly experienced; warm hand-drawn 2D cozy lo-fi anime style, restrained and mature, not overly chibi.
- **Canonical Visual Library:** Always read [character_bible.md](references/character_bible.md) and [asset_catalog.md](references/asset_catalog.md) before planning visuals. Use only verified `CH01`–`CH08` (`assets/character/`) and `BG01`–`BG10` (`assets/backgrounds/`). Never invent asset IDs/paths or silently modify/strip provider marks from original assets.
- **Output Technical Standard:** Vertical `9:16`, `1080×1920`, `30 FPS`, H.264 `yuv420p`, AAC 48 kHz MP4.
- **Integrity & Tool Rules:** Read root `README.md`, `requirements.txt`, and existing scripts before changing code. Always run the repository CLI (`scripts/00_analyze_audio.py`, `scripts/run_pipeline.py`, `scripts/01`–`08`) instead of rebuilding FFmpeg engines. Never fabricate quotations, transcripts, timestamps, BPM, or QA results. Do not use paid APIs without explicit user approval. Verify commercial/TikTok usage rights for images, music, SFX, voice, and original sounds before final publishing.

## Mode Selection & Routing

Locate repository root by `assets/`, `input_books/`, `workspace/`, and `output_videos/`. Resolve the skill directory under `.agent/skills/penguin-book-video/`. Preserve existing episode directories and never modify unrelated episodes.

1. **Choose Production Mode:**
   - **MODE A (`script_first`)** — Use when given a book title, PDF, EPUB, TXT, excerpts, or book-affiliate topic. Supports **Quality Mode** (default, human approval gates) and **Fast Mode** (on request).
   - **MODE B (`audio_first`)** — Use when given an existing sound file (MP3, WAV, M4A, etc.) containing dialogue/monologue and/or music for motivational, emotional storytelling, self-improvement, psychology, or healing videos. Audio is the master timeline; no forced book pitch or affiliate CTA unless explicitly requested.

2. **Route by Episode State:**
   - New book/topic → **MODE A Pre-production**.
   - New sound file (or "chạy MODE B") → **MODE B Stages 1–4** ([audio_first_workflow.md](references/audio_first_workflow.md)).
   - Returned Muse clips (`clips/scene_01.mp4`, …) → **Post-production** (`MODE A` uses `scripts/run_pipeline.py` with `script.json`; `MODE B` uses `scripts/run_pipeline.py` with `scene_plan.json`).
   - Requested revision → Edit only affected artifacts, increment `script_revision` / `plan_revision`, invalidate downstream checkpoints. Read [production_contract.md](references/production_contract.md).

---

## MODE A — Script-first (Book Affiliate)

*(Preserves all v1.0 Quality Mode and Fast Mode behavior.)*

### A1. Intake and book evidence
1. Accept title + book file, title + supplied excerpts/content, or title alone. Prefer the user's original PDF/EPUB/TXT. Inspect `input_books/` and explicit inputs first. Extract readable text using installed tools; preserve page/chapter/section locators and extraction limitations. Do not claim full-book coverage when only an excerpt is available.
2. If title only, identify the correct edition from available reliable sources if permitted. Label secondary material separately. If no trustworthy content supports the proposed insight, save an intake note with missing evidence and stop at `awaiting_source`; ask for a file or excerpts. Do not invent a book summary or copy large portions of copyrighted text.
3. Read [storytelling.md](references/storytelling.md). Write `book_analysis.md` with title, author/edition if verified, source scope, evidence IDs and 5–10 distinct topic candidates if supported. Check existing episodes for duplication.
4. Use user-specified topic if grounded. Otherwise rank candidates and stop at `awaiting_topic` for the user's choice (even in Fast Mode). On selection resume the same episode.

### A2. Narration and scene plan
1. Write `script.md` and `script.json` in Vietnamese (`Mình – Cậu`, female young gentle narration), following Hook → Nỗi đau → Đồng cảm → Insight từ sách → Giải pháp → gentle CTA. Mention the book naturally in the middle/end.
2. Target 50–70 seconds including pauses. Keep one coherent narration and partition it verbatim across scenes; allow silent B-roll.
3. Quality Mode: present topic, script and evidence summary for approval (`awaiting_script_approval`). Fast Mode: continue when evidence and user topic are clear.
4. Read [muse_prompt_template.md](references/muse_prompt_template.md). Choose 2–4 backgrounds when suitable, vary framing, include purposeful B-roll, map each scene to actual `assets/`. Plan clip lengths around confirmed `muse_clip_duration_s` (or provisional 5–8s units if unknown).
5. Write `storyboard.md`, `muse_prompts.md`, `edit_plan.json`, `publishing.md`, and `script.json` matching [script.schema.json](references/script.schema.json).
6. Validate with `.agent/skills/penguin-book-video/scripts/validate_episode.py --repo . --episode workspace/<book_slug>/<episode_id> --mode script_first`. Quality Mode stops at `awaiting_prompt_approval` then `awaiting_muse_clips`; Fast Mode delivers prompts and stops at `awaiting_muse_clips`.

### A3. MODE A Post-production
Read [post_production.md](references/post_production.md) and [quality_control.md](references/quality_control.md). Load the approved `script.json`, `edit_plan.json`, and `clips/scene_XX.mp4`.
1. Run `scripts/run_pipeline.py --book <book_slug> --episode <episode_id> --stage post-production --preview --confirm-clips --resume` (or omit `--preview` for full 1080×1920 draft).
2. The engine synthesizes/imports female Vietnamese voiceover (`vi-VN-HoaiMyNeural` or external audio) as master clock, builds `timeline.json`, burns cream/gold Vietnamese ASS captions, mixes ducked Lo-fi music + permitted SFX, overlays verified book cover when configured, renders `renders/draft.mp4`, and writes `qc_report.json` + `qc_report.md`.
3. Quality Mode stops at `awaiting_final_approval`; after explicit approval, run `--stage export --approve-final --review-id <review_id>` (or `--reviewed` in Fast Mode) to promote `output_videos/<book_slug>/<episode_id>_final.mp4`.

---

## MODE B — Audio-first (Sound-driven Storytelling)

Read [audio_first_workflow.md](references/audio_first_workflow.md) in full before executing MODE B.

### Stage 1 — Audio Intelligence
1. Run `.\.venv\Scripts\python.exe scripts/00_analyze_audio.py --project <project_slug> --episode <episode_id> --audio <sound_path>` (add `--transcript-path` if user supplied `.srt`/`.json`/`.txt`, `--muse-max-s`, `--review-mode`).
2. Produce `audio_analysis.json`, `emotional_arc.json`, and `transcript.srt` (only when measured timed speech exists).
3. Strictly separate `measured` metrics (duration, loudness, silences, RMS energy envelope, climaxes/buildups, optional `librosa` BPM/beats, local ASR transcript/timestamps) from `inferred` suggestions (cut points, scene windows, key lines). **Never fabricate transcript text, timestamps, or BPM if local tools are missing.**

### Stage 2 — Visual Storytelling
1. Refine `emotional_arc.json` interpretations and design a Penguin visual story using visual metaphors (not literal illustration), a strong 0–3s hook, and an emotional climax synced to the sound.
2. Keep `book_promotion_enabled: false` (no forced books or sales CTAs). Derive scene count and durations dynamically from the audio timeline and Muse AI limits.

### Stage 3 — Muse AI Prompt Engineering
1. Produce `storyboard.md`, `scene_plan.json` (matching [scene_plan.schema.json](references/scene_plan.schema.json)), and `muse_prompts.md`.
2. Each scene must provide complete copyable English `image_prompt_en`, `video_prompt_en`, `negative_constraints_en`, start/end frame requirements, exact `reference_assets`, camera/lighting/action details, transitions, and Vietnamese Muse instructions. Mute Muse-generated audio by default (`mute_generated_audio: true`) and never request Muse dialogue/music unless explicitly approved.
3. Validate with `validate_episode.py --repo . --episode workspace/<project_slug>/<episode_id> --mode audio_first`.

### Stage 4 — Human-in-the-loop Checkpoint
Deliver `storyboard.md`, ordered `muse_prompts.md`, exact upload assets per scene, canonical naming (`clips/scene_01.mp4`, …), and regeneration criteria. Stop at `awaiting_prompt_approval` (Quality Mode) or `awaiting_muse_clips` until the user returns the generated clips.

### Stage 5 — Automated Post-Production
1. Validate clips with `validate_episode.py --repo . --episode workspace/<project_slug>/<episode_id> --mode audio_first --clips`.
2. Run `scripts/run_pipeline.py --project <project_slug> --episode <episode_id> --stage post-production --confirm-clips --resume` (with `--preview` first if iterating).
3. Engine executes `check-assets` → `probe-clips` → `prepare-audio` (untouched original sound as master timeline, zero TTS, zero speed change) → `timeline` (`edit_timeline.json`) → `subtitles` (`subtitles.srt`/`subtitles.ass`) → `mix-audio` → `render` → `qc` (`quality_report.md` + `qc_report.json`).
4. Review `renders/draft.mp4` and `quality_report.md`, remind the user to verify original sound copyright/TikTok rights, then run `--stage export --approve-final --review-id <review_id>` (or `--reviewed`) to publish `output_videos/<project_slug>/<episode_id>/final_video.mp4`.

## Pilot

For “Phương pháp học Simon” (MODE A), use [pilot_simon.md](references/pilot_simon.md) to guide intake/testing. It is not book evidence.

# DEVELOPMENT_STATUS.md — Penguin Book Affiliate Video Editing Engine

Cập nhật lần cuối: `2026-12-08` (Antigravity — Tiếp quản & Hoàn thiện từ bản bàn giao của OpenAI Codex).

---

## 1. Mục tiêu dự án

Xây dựng hệ thống bán tự động sản xuất video TikTok Book Affiliate dạng dọc (`1080×1920`, `30 FPS`, `H.264/yuv420p`, `AAC 48 kHz`, `50–70 giây`) cho kênh nhân vật chim cánh cụt mặc áo len kem, đeo kính tròn, giọng nữ Việt dịu dàng, xưng hô “Mình – Cậu”, phụ đề màu kem (`#F5EFE6`) highlight vàng ấm (`#EBC17E`), có ducking nhạc nền, SFX, overlay bìa sách thật, cổng kiểm duyệt (`review_id`) và không tự động đăng TikTok.

---

## 2. Kiến trúc hiện tại

- **Skill tiền kỳ & điều phối (`.agent/skills/penguin-book-video/`):**
  - `SKILL.md` và các tài liệu `references/` (`asset_catalog.md`, `character_bible.md`, `storytelling.md`, `muse_prompt_template.md`, `production_contract.md`, `post_production.md`, `quality_control.md`, `pilot_simon.md`, `script.schema.json`).
  - `scripts/validate_episode.py`: kiểm tra hợp đồng `script.json` và sự tồn tại của file tham chiếu/clips.
- **Thư viện hậu kỳ Python (`penguin_video/`):**
  - `assets.py`, `voiceover.py`, `clips.py`, `timeline.py`, `subtitles.py`, `audio.py`, `render.py`, `qc.py`, `pipeline.py`, `state.py`, `cli.py`, `config.py`, `models.py`, `paths.py`, `media_utils.py`, `io_utils.py`, `logging_utils.py`.
- **CLI người dùng (`scripts/`):**
  - `run_pipeline.py` (mặc định `--stage post-production`) và 8 script theo từng công đoạn: `01_check_assets.py` đến `08_quality_check.py`.
- **Cấu hình & môi trường:**
  - `config/video_settings.json`, `requirements.txt`, `.venv/` (Python 3.13.2), `.tools/ffmpeg.exe` & `.tools/ffprobe.exe`.

---

## 3. Những gì Codex đã triển khai và được xác minh

1. **Toàn bộ thư viện `penguin_video/` (17 module + `__init__.py`):**
   - Preflight môi trường & kho `assets/` (`assets.py`).
   - Tổng hợp giọng đọc Edge TTS (`vi-VN-HoaiMyNeural`), hỗ trợ cấu hình `rate`/`pitch`/`volume`, cache theo segment, retry khi lỗi mạng, nhập bản thu ngoài (`external`) + JSON mốc đo thời gian thực tế (`voiceover.py`).
   - Kiểm tra clip Muse qua FFprobe, kiểm tra `vfrdet`, thứ tự clip, trùng take, trích ảnh đại diện `previews/clips/`, xác nhận SHA-256 + `script_revision` (`clips.py`).
   - Dựng `timeline.json` chuẩn khung hình từ thời lượng lời thoại thực tế; hỗ trợ trim, slow-down (`min_speed`), giữ khung cuối (`max_hold_s`), B-roll có kiểm quyền, crossfade (`overlap_frames`), và `cover_overlay` (`timeline.py`).
   - Sinh phụ đề UTF-8 `subtitles.srt` và `subtitles.ass` đúng quy chuẩn màu kem + highlight vàng ấm, vùng an toàn TikTok, kiểm tra font tiếng Việt (`subtitles.py`).
   - Trộn âm thanh đa lớp: giọng đọc + nhạc nền loop mượt + `sidechaincompress` ducking + ambience + SFX có kiểm tra `rights` + chuẩn hóa `loudnorm` không clipping (`audio.py`).
   - Render FFmpeg chuẩn hóa từng cảnh (`pad`/`crop` có kiểm `crop_approved`), nối cảnh (`concat`/`xfade`), chèn `cover_overlay`, burn-in phụ đề ASS, xuất `preview.mp4` và `draft.mp4` (`render.py`).
   - QC tự động + checklist thủ công (`qc.py`), sinh `review_id` gắn SHA-256 đầu vào và bản draft.
   - Điều phối checkpoint, `.pipeline.lock`, cache SHA-256, bảo vệ cổng duyệt Quality/Fast Mode và bảo vệ file final bằng `--overwrite-approved` (`pipeline.py`, `state.py`, `cli.py`).
2. **Toàn bộ 9 script CLI** trong `scripts/` (`01_check_assets.py`–`08_quality_check.py`, `run_pipeline.py`).
3. **Cấu hình & Tiền kỳ tập pilot:** `config/video_settings.json`, `workspace/phuong-phap-simon/episode_001/` (`book_analysis.md`, `script.md`, `script.json`, `storyboard.md`, `muse_prompts.md`, `edit_plan.json`, `publishing.md`, `production_state.json`).
4. **Bộ test ban đầu:** 18 test trong `tests/test_engine.py` và `tests/conftest.py`.

---

## 4. Những gì Antigravity đã bổ sung hoặc sửa

1. **Sửa lỗi trong `penguin_video/`:**
   - `penguin_video/assets.py` (dòng 71): sửa điều kiện `kind == "background"` thành `kind == "backgrounds"` để kích hoạt lại cảnh báo tỷ lệ khung hình khi background không đạt 9:16.
   - `penguin_video/subtitles.py` (`_highlight`): chuẩn hóa Unicode `NFC` cho cả danh sách từ khóa `highlight_keywords` và từng dòng phụ đề trước khi khớp regex, tránh lệch NFC/NFD tiếng Việt.
2. **Hoàn thiện `requirements.txt`:**
   - Bổ sung tường minh `aiohttp==3.14.5` (được `penguin_video/voiceover.py` import trực tiếp) cùng `edge-tts==7.4.2`, `Pillow==12.3.0`, `jsonschema==4.26.0`, `pytest==9.1.1`.
3. **Mở rộng bộ kiểm thử (`tests/test_engine.py`):**
   - Giữ nguyên 18 test của Codex và bổ sung 5 test mới (tổng 23 test): `test_background_aspect_warning`, `test_edge_tts_synthesis_cache_and_retry`, `test_timeline_short_clip_slowdown_hold_broll_and_deficit`, `test_subtitle_ass_highlight_and_placement`, `test_fast_mode_export_gate`.
4. **Tích hợp Skill (`SKILL.md` và `references/post_production.md`):**
   - Hướng dẫn rõ Antigravity gọi trực tiếp `scripts/run_pipeline.py` và các CLI có sẵn trong `scripts/` khi nhận clip Muse từ người dùng, không viết lại engine từ đầu; giữ nguyên mọi quyết định sáng tạo.
5. **Hoàn thiện `README.md` tiếng Việt:**
   - Bổ sung bảng kiến trúc module `penguin_video/`, hướng dẫn kích hoạt `.venv`, dùng `book_content.txt` độc lập, câu lệnh mẫu gọi Antigravity hậu kỳ, giải thích cơ chế vô hiệu hóa cache và hướng dẫn chi tiết cho tập pilot Phương pháp học Simon.
6. **Xác minh thực tế toàn bộ hệ thống & tạo `DEVELOPMENT_STATUS.md`.**

- **Nâng cấp Dual-Mode (MODE A Script-first + MODE B Audio-first):**
  - Thêm `penguin_video/audio_analysis.py` + CLI `scripts/00_analyze_audio.py` cho Stage 1 Audio Intelligence (FFprobe/FFmpeg loudness & silence, RMS energy curve, buildup/climax windows, tùy chọn `faster-whisper`/`openai-whisper` + `librosa`, hỗ trợ `--transcript-path`, phân tách rõ `measured` vs `inferred`, tuyệt đối không bịa transcript/timestamps/BPM).
  - Thêm `scene_plan.schema.json`, nâng cấp `validate_episode.py` hỗ trợ `--mode auto|script_first|audio_first`, cập nhật `SKILL.md` (v2.0) và `references/audio_first_workflow.md`.
  - Mở rộng `models.py`, `paths.py`, `config.py`, `assets.py`, `timeline.py`, `subtitles.py`, `audio.py` (`mix_audio_master`), `render.py` (`fadeblack` + xử lý video không phụ đề), `qc.py` (`quality_report.md`), `pipeline.py` (`prepare-audio`), và `cli.py` (`--project`, `--stage analyze-audio`, `--stage prepare-audio`) mà vẫn giữ nguyên 100% tương thích ngược MODE A.
  - Thêm `requirements-audio.txt` (tùy chọn cục bộ, không paid API) và `input_audio/.gitkeep` (đã thêm vào `.gitignore`).

---

## 5. Trạng thái các module

### Các module đã hoàn thành & đã kiểm chứng
- `penguin_video/assets.py` — Đã hoàn thành, chạy thực tế (`scripts/01_check_assets.py`).
- `penguin_video/clips.py` — Đã hoàn thành, kiểm chứng qua `pytest` & smoke test.
- `penguin_video/timeline.py` — Đã hoàn thành, kiểm chứng qua `pytest` & smoke test (slow-down, hold, B-roll, crossfade, cover overlay).
- `penguin_video/subtitles.py` — Đã hoàn thành, kiểm chứng trực quan trên ảnh PNG render 1080×1920 (tiếng Việt có dấu, màu kem, highlight vàng ấm).
- `penguin_video/audio.py` — Đã hoàn thành, kiểm chứng `ducking_applied: true`, `integrated_lufs: -15.04`, `true_peak_dbtp: -13.18` trên smoke test.
- `penguin_video/render.py` — Đã hoàn thành, xuất hợp lệ MP4 `540×960` (preview) và `1080×1920` (full draft) `30 FPS`, `H.264/yuv420p`, `AAC 48 kHz`, `+faststart`.
- `penguin_video/qc.py` — Đã hoàn thành, kiểm tra giải mã, black/static/silence frames, clipping, subtitle timing, cover overlay check và cấp `review_id`.
- `penguin_video/pipeline.py`, `state.py`, `cli.py`, `config.py`, `models.py`, `paths.py`, `media_utils.py`, `io_utils.py` — Đã hoàn thành, kiểm chứng checkpoint, resume, cache invalidation, approval gate và `--overwrite-approved`.
- `penguin_video/voiceover.py` — Logic external audio, cache, retry và Edge TTS `WordBoundary` đã hoàn thành và kiểm chứng qua mocked unit test + external audio thật trong smoke test; **chưa chạy thử kết nối mạng Edge TTS trực tiếp trong phiên này**.

### Các phần chưa hoàn thành / Chờ người dùng
- Sản xuất tập pilot thật `workspace/phuong-phap-simon/episode_001/`: chưa chạy hậu kỳ thật vì cần chốt mốc duyệt prompt (`approved_prompt_revision`), đối chiếu trực quan 9 clip Muse trong `clips/`, và xác minh bản quyền thương mại cho nhạc nền/SFX.

---

## 6. Các quyết định kỹ thuật quan trọng

1. **Giọng đọc làm đồng hồ chính (Master Clock):** `timeline.py` tính độ dài từng cảnh theo `voiceover_timestamps.json` thực tế, tự điều chỉnh tốc độ (`min_speed: 0.85`), giữ khung ngắn (`max_hold_s: 0.35`) hoặc chèn B-roll, không co giãn giọng đọc theo clip.
2. **Bảo vệ đầu ra đã duyệt:** Mọi thay đổi đầu vào (`script.json`, `edit_plan.json`, clips, cấu hình, font, code engine) đều làm thay đổi SHA-256 và vô hiệu hóa `review_id` cũ; `export` từ chối ghi đè file final đã có trừ khi truyền `--overwrite-approved`.
3. **Không đụng tới tài nguyên gốc & dữ liệu pilot:** Giữ nguyên `assets/`, `input_books/` và toàn bộ file trong `workspace/phuong-phap-simon/episode_001/`.
4. **Đường dẫn FFmpeg độc lập theo phiên:** `Media` tự tìm `.tools/ffmpeg.exe` dưới `--root` truyền vào hoặc biến môi trường `PENGUIN_FFMPEG` / `PENGUIN_FFPROBE`. Khi chạy test với `--root` tách biệt (như `output_videos/_smoke_test`), cần set `PENGUIN_FFMPEG` và `PENGUIN_FFPROBE` hoặc có `ffmpeg` trên `PATH`.

---

## 7. Các lệnh CLI hiện có

- `scripts/01_check_assets.py` (`--stage check-assets`)
- `scripts/02_generate_voiceover.py` (`--stage voiceover`)
- `scripts/03_probe_clips.py` (`--stage probe-clips`)
- `scripts/04_build_timeline.py` (`--stage timeline`)
- `scripts/05_generate_subtitles.py` (`--stage subtitles`)
- `scripts/06_mix_audio.py` (`--stage mix-audio`)
- `scripts/07_render_video.py` (`--stage render`)
- `scripts/08_quality_check.py` (`--stage qc`)
- `scripts/run_pipeline.py` (`--stage post-production` hoặc `--stage export`, hỗ trợ `--preview`, `--resume`, `--force`, `--dry-run`, `--confirm-clips`, `--approve-final`, `--reviewed`, `--review-id`, `--overwrite-approved`, `--config`, `--root`)

---

## 8. Kết quả kiểm thử thực tế

- **`pip check`:** `No broken requirements found.` (exit `0`).
- **`python -m compileall -q penguin_video scripts tests`:** exit `0`.
- **CLI `--help` (9/9 scripts):** tất cả exit `0`.
- **`scripts/01_check_assets.py`:** exit `0`, ghi báo cáo `output_videos/_preflight/asset_report.md` (17 warnings: 8 character PNG thiếu alpha, 5 music & 4 SFX chưa xác minh bản quyền thương mại; tất cả Python/packages/FFmpeg/FFprobe/encoders/filters/font tiếng Việt `arial.ttf`/10 backgrounds đều `PASS`).
- **`validate_episode.py --clips` trên `workspace/phuong-phap-simon/episode_001`:** exit `0` (`PASS: script structure, references, planned duration and requested file checks. Media/evidence QA still required.`).
- **`pytest` (chạy với `-p no:cacheprovider --basetemp <scratch>` do giới hạn ACL sandbox trên `.pytest_cache` và `%TEMP%`):**
  - **23 passed, 0 failed, 0 skipped** (trong `69.93s`).
- **Synthetic End-to-End Smoke Test (1080×1920, isolate tại `output_videos/_smoke_test/`):**
  - Đã tạo hợp lệ `preview.mp4` (`540×960`, `30 fps`, `h264/yuv420p`, `aac 48000 Hz`, `6.000s`).
  - Đã tạo hợp lệ `draft.mp4` (`1080×1920`, `30 fps`, `h264/yuv420p`, `aac 48000 Hz`, `6.000s`).
  - Đã tạo hợp lệ `episode_001_final.mp4` (`1080×1920`, `30 fps`, `6.000s`), `episode_001_publishing.md`, `episode_001_qc_report.md`.
  - Đã kiểm tra trực quan khung hình `scene_01_hook.png` và `cover_scene_02.png` (phụ đề tiếng Việt màu kem + highlight vàng ấm + overlay bìa sách đúng vị trí an toàn).
  - Đã kiểm tra cache reuse (`reused`), từ chối export thiếu `review_id`, vô hiệu hóa `review_id` cũ khi sửa `edit_plan.json`, bảo vệ file final hiện hữu và cho phép ghi đè với `--overwrite-approved`.

---

## 9. Các artifact kiểm thử hiện có

- Preflight: `output_videos/_preflight/asset_report.md`, `output_videos/_preflight/asset_manifest.json`
- Synthetic smoke test (gitignored):
  - Preview: `output_videos/_smoke_test/workspace/sach-thu/episode_001/renders/preview.mp4`
  - Full Draft: `output_videos/_smoke_test/workspace/sach-thu/episode_001/renders/draft.mp4`
  - Final Export: `output_videos/_smoke_test/output_videos/sach-thu/episode_001_final.mp4`
  - QC & Frames: `output_videos/_smoke_test/workspace/sach-thu/episode_001/qc_report.md`, `qc_report.json`, `previews/draft/scene_01_hook.png`, `previews/draft/cover_scene_02.png`
  - Audio Report: `output_videos/_smoke_test/workspace/sach-thu/episode_001/audio/audio_report.json`

---

## 10. Lỗi đang tồn tại & Known Limitations

1. **Edge TTS trực tiếp qua mạng:** Chưa kiểm thử kết nối live tới Microsoft Edge TTS trong phiên này (chỉ kiểm chứng qua mock `EdgeTTSException` + `WordBoundary` trong `pytest`). Nếu môi trường thực tế bị lỗi/chặn mạng Edge TTS, sử dụng `voice.provider: "external"` với file thu + `timing_path`.
2. **Sandbox ACL khi chạy pytest mặc định:** Trong sandbox Windows bị hạn chế ghi vào `.pytest_cache` và `AppData\Local\Temp`, chạy trần `pytest` gây `PermissionError`; cần chạy với `-p no:cacheprovider --basetemp <thư_mục_ghi_được>` hoặc chạy ở terminal người dùng bình thường.
3. **Tình trạng Pilot `phuong-phap-simon/episode_001`:**
   - Đã có đủ 9 clip `scene_01.mp4`–`scene_09.mp4` (`720×1280`, `24 fps`, `H.264/AAC`, độ dài `5.0s–10.0s`).
   - Còn các blocker sau trong `production_state.json` & `edit_plan.json`:
     - `status` đang là `awaiting_prompt_approval` (`approved_prompt_revision: null`).
     - Phạm vi nội dung sách mới có bìa + 3 ảnh mục lục (`book_content.txt` phân biệt rõ phần diễn giải không phải nguồn trích sách).
     - Quyền thương mại/affiliate cho `assets/music/02_cozy_lofi_night.mp3.wav`, `assets/sfx/*.mp3.mp3` và giọng `vi-VN-HoaiMyNeural` vẫn đang ở trạng thái chưa xác minh (`unverified_requires_user_check`).
     - 10 ảnh nền gốc `assets/backgrounds/` có dấu sao nhỏ của Gemini ở góc dưới phải (cần giữ nguyên file gốc và tự kiểm tra khung hình khi review draft).

---

## 11. Next Actions & Hướng dẫn tiếp tục cho AI Agent khác

1. Không chỉnh sửa hay xóa các module `penguin_video/` đang hoạt động tốt nếu không có lỗi mới phát hiện.
2. Khi người dùng xác nhận duyệt storyboard/prompt và bản quyền âm thanh cho `workspace/phuong-phap-simon/episode_001/`, cập nhật `production_state.json` (`approved_prompt_revision: 1`, `status: "awaiting_muse_clips"`), cập nhật `rights` trong `edit_plan.json`, sau đó chạy:
   - `.\.venv\Scripts\python.exe scripts/run_pipeline.py --book phuong-phap-simon --episode episode_001 --stage post-production --preview --confirm-clips --resume`
   - Kiểm tra `renders/preview.mp4` và thử kết nối Edge TTS live (`vi-VN-HoaiMyNeural`).
   - Chạy bản full `1080×1920`, đọc `qc_report.md`, chờ người dùng duyệt `review_id` rồi `--stage export --approve-final --review-id <id>`.

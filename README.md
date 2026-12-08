# 🐧 Penguin Book Affiliate & Audio-first Storytelling

Hệ thống bán tự động sản xuất video kể chuyện dọc (9:16, 1080×1920, 30 FPS) cho kênh TikTok nhân vật chim cánh cụt mặc áo len kem, đeo kính tròn, phong cách Warm Cozy Lo-fi 2D Anime. Hỗ trợ hai quy trình độc lập:
- **MODE A (`script_first`):** Kể chuyện giới thiệu sách TikTok Book Affiliate (giọng đọc nữ “Mình – Cậu” qua Edge TTS hoặc bản thu ngoài, nhạc nền, SFX, overlay bìa sách).
- **MODE B (`audio_first`):** Video truyền động lực / chữa lành / tâm lý / storytelling xây kênh dựa trên file âm thanh có sẵn (giữ nguyên âm thanh gốc làm đồng hồ chính, không ép chèn sách hay CTA bán hàng).

Hệ thống không tự động đăng TikTok.

## Kiến trúc hệ thống & Vai trò các thành phần

| Thành phần | Vai trò |
| --- | --- |
| Antigravity | Chạy [skill penguin-book-video](.agent/skills/penguin-book-video/SKILL.md) ở **MODE A** (phân tích sách, viết kịch bản) hoặc **MODE B** (phân tích âm thanh, thiết kế visual metaphors, storyboard, prompt Image+Video Muse AI) và điều phối CLI hậu kỳ. |
| Muse AI | Công cụ tạo chuyển động thủ công từ ảnh tham chiếu; người dùng tạo và tải từng clip cảnh về `workspace/<slug>/<episode_id>/clips/`. |
| Python Engine (`penguin_video/`) | Phân tích âm thanh cục bộ (`audio_analysis.py`), đo thời lượng, kiểm tra clip, lập timeline theo khung hình, tạo phụ đề SRT/ASS, trộn/giữ âm thanh gốc, render MP4 9:16 và chạy QC kỹ thuật. |

```text
Nguồn sách (input_books/) → Phân tích & Kịch bản → Storyboard & Prompt Muse
                                                          ↓ (Thủ công trên Muse AI)
MP4 đã duyệt (output_videos/) ← Export Gate ← QC ← Render ← Timeline, Âm thanh, Phụ đề ← Clip Muse
```

Skill điều phối các quyết định sáng tạo và trạng thái duyệt trong `production_state.json`. Video Editing Engine đọc dữ liệu đã duyệt trong `script.json`, `edit_plan.json` và `production_state.json` để thực hiện hậu kỳ tất định.

### Các module trong `penguin_video/`

| Module | Chức năng chính |
| --- | --- |
| `assets.py` | Preflight môi trường (Python, thư viện, FFmpeg/FFprobe, codec/filter, font tiếng Việt) và kiểm kê `assets/` (`CH01`–`CH08`, `BG01`–`BG10`, nhạc nền, SFX). |
| `audio_analysis.py` | Phân tích âm thanh đầu vào cho MODE B (duration, loudness, khoảng lặng, đường năng lượng RMS, cao trào, tùy chọn `faster-whisper`/`whisper`/`librosa`), và chuẩn bị `master_audio.wav` giữ nguyên sound gốc. |
| `voiceover.py` | (MODE A) Tổng hợp giọng đọc nữ tiếng Việt qua Edge TTS (cache theo segment, retry khi lỗi mạng) hoặc nhập bản thu ngoài (`external`) + file mốc thời gian; đo thời lượng thực tế làm đồng hồ chính. |
| `clips.py` | Kiểm tra clip Muse bằng FFprobe (`vfrdet`, độ phân giải, FPS, luồng âm thanh), trích khung hình đại diện và gắn SHA-256 + `script_revision` vào `clip_manifest.json`. |
| `timeline.py` | Dựng `timeline.json` chuẩn khung hình 30 FPS từ độ dài lời thoại thực tế; xử lý trim, làm chậm (`min_speed`), giữ khung cuối (`max_hold_s`), ghép B-roll, chồng hình crossfade và `cover_overlay`. |
| `subtitles.py` | Sinh `subtitles.srt` và `subtitles.ass` UTF-8 màu kem (`#F5EFE6`), highlight từ khóa vàng ấm (`#EBC17E`), căn chỉnh vùng an toàn TikTok và kiểm tra không chồng chéo thời gian. |
| `audio.py` | Trộn `voiceover.wav`, nhạc nền (loop mượt + sidechain ducking thực tế), ambience và SFX đã xác nhận quyền; chuẩn hóa loudness (LUFS / true peak) ra `final_audio.wav`. |
| `render.py` | Chuẩn hóa từng cảnh (pad/crop theo `crop_policy`), nối cắt/xfade, chèn `cover_overlay`, burn-in phụ đề ASS bằng FFmpeg và xuất MP4 H.264 (`yuv420p`, AAC 48 kHz, `+faststart`). |
| `qc.py` | Kiểm tra giải mã, độ phân giải, FPS, đồng bộ A/V, black/static/silence frames, clipping, timing phụ đề, đối chiếu overlay bìa sách và tạo `review_id` trong `qc_report.json`/`qc_report.md`. |
| `pipeline.py` & `state.py` | Điều phối các công đoạn, khóa tiến trình (`.pipeline.lock`), cache & vô hiệu hóa cache theo SHA-256, cổng duyệt và bảo vệ bản final (`--overwrite-approved`). |
| `cli.py`, `config.py`, `models.py`, `paths.py`, `media_utils.py`, `io_utils.py` | Giao diện dòng lệnh, nạp/kiểm tra `config/video_settings.json`, xác thực `script.json` & `edit_plan.json`, chuẩn hóa đường dẫn repo-relative và ghi file nguyên tử. |

## Cấu trúc thư mục

```text
penguin-book-affiliate/
  .agent/skills/penguin-book-video/  Skill, schema, tài liệu hướng dẫn và validate_episode.py
  assets/
    character/                     CH01–CH08 (8 biểu cảm nhân vật chim cánh cụt)
    backgrounds/                   BG01–BG10 (10 bối cảnh dọc 9:16)
    music/                         Nhạc nền Lo-fi / Piano / Acoustic
    sfx/                           Hiệu ứng âm thanh môi trường và hành động
    fonts/                         Tùy chọn, đặt font tiếng Việt có giấy phép tại đây
  input_books/<book_slug>/         book_content.txt, PDF, EPUB, trích đoạn, ảnh bìa đúng ấn bản
  workspace/<book_slug>/<episode_id>/
    book_analysis.md
    script.md, script.json
    storyboard.md, muse_prompts.md
    edit_plan.json, production_state.json, publishing.md
    keyframes/, clips/
    audio/, subtitles/, renders/, previews/
    clip_manifest.json, timeline.json, qc_report.json, qc_report.md
  output_videos/<book_slug>/       MP4 final đã duyệt, publishing.md và qc_report.md
  output_videos/_preflight/        Báo cáo môi trường và kho tài nguyên
  scripts/                         CLI điều phối (run_pipeline.py) và 8 script theo từng bước
  penguin_video/                   Thư viện Python cốt lõi
  config/video_settings.json       Cấu hình mặc định
  tests/                           Unit test & synthetic end-to-end test (pytest)
  requirements.txt, .gitignore, README.md, DEVELOPMENT_STATUS.md
```

> **Lưu ý GitHub & `.gitignore`:** Toàn bộ nội dung bên trong `input_books/`, `workspace/` và `output_videos/` (chỉ giữ lại file `.gitkeep` để giữ cấu trúc thư mục) đã được loại trừ trong [`.gitignore`](.gitignore) để tránh đẩy file sách bản quyền, clip Muse nặng và video render lên GitHub.

## Hướng dẫn cài đặt trên Windows PowerShell

Mở PowerShell tại thư mục gốc repository. Yêu cầu Python 3.11 trở lên và bản FFmpeg/FFprobe hỗ trợ `libx264`, `aac`, `libmp3lame`, `ass`, `xfade`, `zoompan`, `sidechaincompress`, `loudnorm`, `blackdetect`, `freezedetect`, `silencedetect`.

### 1. Tạo và kích hoạt `.venv`, cài đặt `requirements.txt`

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip check
```

Nếu PowerShell chặn chạy `Activate.ps1` do ExecutionPolicy, có thể gọi trực tiếp Python trong `.venv` mà không cần kích hoạt shell:

```powershell
$python = './.venv/Scripts/python.exe'
& $python -m pip install -r requirements.txt
& $python -m pip check
```

### 2. Cài đặt và kiểm tra FFmpeg / FFprobe

Tải bản Windows Essentials từ [trang tải FFmpeg](https://ffmpeg.org/download.html), giải nén và đặt `ffmpeg.exe` cùng `ffprobe.exe` vào thư mục `.tools/` ở gốc repo (hoặc cài qua PATH hệ thống). Có thể chỉ định đường dẫn riêng trong phiên PowerShell qua `PENGUIN_FFMPEG` và `PENGUIN_FFPROBE`.

```powershell
& ./.tools/ffmpeg.exe -version
& ./.tools/ffprobe.exe -version
```

*(Lưu ý: `ffmpeg` và `ffprobe` là công cụ nhị phân hệ thống, không phải gói Python trong `requirements.txt`. Trên macOS/Linux, dùng `.venv/bin/python` và cài thêm font tiếng Việt như Noto Sans hoặc DejaVu Sans nếu máy chưa có Arial.)*

### 3. Kiểm tra môi trường và tài nguyên gốc

```powershell
& ./.venv/Scripts/python.exe scripts/01_check_assets.py
Get-Content -Encoding UTF8 output_videos/_preflight/asset_report.md
```

## Chuẩn bị dữ liệu sách (`input_books/`) và tài nguyên

1. **Định dạng `input_books/<book_slug>/`:** Đặt tên thư mục bằng slug ASCII chữ thường (ví dụ `phuong-phap-simon`). Có thể cung cấp PDF, EPUB, ảnh bìa (`cover.png`), ảnh chụp trang/mục lục, hoặc **chỉ dùng file `book_content.txt`** (UTF-8) mà không cần PDF/EPUB. Nếu dùng `book_content.txt` hoặc ảnh mục lục, hãy ghi rõ phạm vi nguồn bên trong để Skill không suy diễn ngoài dữ liệu thật.
2. **Ảnh tham chiếu nhân vật và bối cảnh:** Dùng đúng mã `CH01`–`CH08` trong `assets/character/` và `BG01`–`BG10` trong `assets/backgrounds/` theo [danh mục tài nguyên](.agent/skills/penguin-book-video/references/asset_catalog.md).
3. **Nhạc nền và SFX:** Dùng đúng tên file trong `assets/music/` và `assets/sfx/` (kể cả file đuôi kép như `.mp3.wav` hay `.mp3.mp3`). Cần xác nhận quyền dùng thương mại/affiliate (`rights: "approved"` hoặc `"original"` trong `edit_plan.json`) trước khi xuất bản thật.

## Hướng dẫn sử dụng Agent (Antigravity) để làm trọn bộ video clip

Bạn chỉ cần mở repository này trong **Antigravity** (agent sẽ tự động đọc và tuân theo [skill `penguin-book-video`](.agent/skills/penguin-book-video/SKILL.md) cùng engine hậu kỳ `scripts/run_pipeline.py`), rồi lần lượt đi qua 7 bước dưới đây bằng các câu lệnh tiếng Việt tự nhiên.

### Bước 1 — Chuẩn bị sách đầu vào (`input_books/`)
- Tạo thư mục `input_books/<book_slug>/` (ví dụ `input_books/phuong-phap-simon/`) và đặt file nguồn (`book_content.txt`, PDF, EPUB hoặc ảnh chụp trang/mục lục) kèm ảnh bìa đúng ấn bản (`cover.png`).
- Nếu không có PDF/EPUB, chỉ cần dùng file `book_content.txt` là đủ.

### Bước 2 — Nhờ Agent phân tích sách & đề xuất chủ đề
- **Quality Mode (mặc định, dừng duyệt từng mốc):**
  > “Dùng skill penguin-book-video, Quality Mode. Phân tích sách trong `input_books/<book_slug>/`, trích bằng chứng có căn cứ, đề xuất 5–10 chủ đề phù hợp Gen Z và chờ mình chọn.”
- **Fast Mode (tự chạy mạch khi đã rõ chủ đề):**
  > “Dùng skill penguin-book-video, Fast Mode. Phân tích `input_books/<book_slug>/` và đề xuất chủ đề nhanh cho mình chọn.”

Agent sẽ tạo `workspace/<book_slug>/episode_001/book_analysis.md` và dừng tại `awaiting_topic`.

### Bước 3 — Chọn chủ đề & nhờ Agent viết kịch bản (50–70 giây)
> “Chọn chủ đề `[ID, ví dụ T01]`. Hãy viết kịch bản 50–70 giây theo đúng phong cách Mình – Cậu và dừng lại để mình duyệt lời đọc.”

Agent tạo `script.md`, `script.json`, cập nhật `production_state.json` sang `awaiting_script_approval` và chờ bạn duyệt (hoặc sửa lời thoại theo góp ý của bạn).

### Bước 4 — Duyệt kịch bản & nhờ Agent tạo Storyboard + Prompt Muse AI
> “Mình duyệt kịch bản này. Hãy tạo `storyboard.md`, `muse_prompts.md`, `edit_plan.json`, `publishing.md` dùng đúng ảnh trong `assets/` và kiểm tra hợp đồng tập giúp mình.”

*(Nếu biết giới hạn clip trên Muse AI, ví dụ tối đa 5 giây và tối đa 2 ảnh tham chiếu, bạn có thể nhắn kèm ngay ở bước này để Agent chia shot hợp lý.)* Agent sẽ tự chạy `validate_episode.py` và dừng ở `awaiting_prompt_approval` → `awaiting_muse_clips`.

### Bước 5 — Tạo clip thủ công trên Muse AI & lưu vào workspace
1. Mở `workspace/<book_slug>/episode_001/muse_prompts.md`.
2. Với mỗi cảnh (`scene_01`, `scene_02`, …):
   - Tải đúng ảnh nền (`BGxx`) và ảnh nhân vật (`CHxx`) theo hướng dẫn (cảnh B-roll chỉ tải ảnh nền).
   - Copy phần **Prompt tiếng Anh**, chọn tỷ lệ dọc **9:16**, tắt âm thanh/thoại gốc.
3. Tải từng clip về và lưu **đúng tên** `scene_01.mp4`, `scene_02.mp4`, … vào thư mục:
   `workspace/<book_slug>/episode_001/clips/`
   *(Mỗi `scene_id` chỉ giữ 1 file `.mp4` chính trong `clips/`; bản nháp thừa cần chuyển ra ngoài thư mục này.)*

### Bước 6 — Nhờ Agent hậu kỳ & xuất bản Preview / Full Draft
Sau khi đưa đủ clip vào `clips/` (và xác nhận quyền dùng nhạc/SFX nếu xuất bản thương mại), nhắn Agent:
> “Tôi đã đưa đầy đủ clip Muse AI vào workspace của `<book_slug>/episode_001`. Hãy sử dụng skill penguin-book-video để kiểm tra clip, tạo giọng đọc, phụ đề, trộn nhạc/SFX và xuất bản preview.”

Agent sẽ không viết lại code từ đầu mà chạy trực tiếp `scripts/run_pipeline.py` (`probe-clips` → `voiceover` → `timeline` → `subtitles` → `mix-audio` → `render` → `qc`) để xuất:
- Bản xem nhanh: `workspace/<book_slug>/episode_001/renders/preview.mp4` (540×960)
- Hoặc bản nháp đầy đủ (khi bạn yêu cầu render full draft): `workspace/<book_slug>/episode_001/renders/draft.mp4` (1080×1920, 30 FPS) kèm `qc_report.md`.

### Bước 7 — Duyệt bản nháp & nhờ Agent xuất video Final (hoặc chỉnh sửa)
- Mở `renders/draft.mp4` và `qc_report.md` để xem lại hình ảnh, dấu tiếng Việt, vị trí phụ đề, ảnh bìa và nghe thử trên loa điện thoại.
- **Nếu cần chỉnh sửa** (ví dụ đổi màu/từ khóa highlight, đổi nhạc nền, đổi đoạn lời đọc):
  > “Sửa giúp mình [mô tả thay đổi, ví dụ: đổi nhạc sang `01_melancholic_rain_piano.mp3.wav` / bỏ highlight từ X] rồi render lại full draft.”
- **Khi hài lòng hoàn toàn**, gửi xác nhận để Agent xuất gói hoàn chỉnh (hệ thống **không** tự động đăng lên TikTok):
  > “Mình duyệt bản nháp này (kiểm tra xong `review_id` trong `qc_report.json`). Hãy xuất bản video final và `publishing.md` sang `output_videos/`.”

Agent sẽ chạy `--stage export` kèm `--review-id` để tạo `output_videos/<book_slug>/episode_001_final.mp4`, `episode_001_publishing.md` và `episode_001_qc_report.md`.

> **Mẹo kiểm tra hợp đồng nhanh (tùy chọn):**
> ```powershell
> & ./.venv/Scripts/python.exe .agent/skills/penguin-book-video/scripts/validate_episode.py --repo . --episode workspace/<book_slug>/<episode_id> --clips
> ```

## Các lệnh CLI hậu kỳ (PowerShell)

Thiết lập biến phiên PowerShell cho tập cần xử lý:

```powershell
$python = './.venv/Scripts/python.exe'
$runner = 'scripts/run_pipeline.py'
$book = 'phuong-phap-simon'
$episode = 'episode_001'
$ep = "workspace/$book/$episode"
```

### 1. Kiểm tra hợp đồng tập & probe clip Muse

```powershell
& $python .agent/skills/penguin-book-video/scripts/validate_episode.py --repo . --episode $ep --clips
& $python $runner --book $book --episode $episode --stage probe-clips
```

Kiểm tra ảnh trích xuất tại `$ep/previews/clips/`. Khi xác nhận đúng phiên bản storyboard, truyền `--confirm-clips` ở lần chạy hậu kỳ đầu tiên.

### 2. Dry-run, Preview (540×960) và Full Review Draft (1080×1920)

```powershell
# Kiểm tra sẵn sàng và liệt kê các bước sẽ chạy (không ghi file)
& $python $runner --book $book --episode $episode --stage post-production --dry-run

# Chạy trọn luồng hậu kỳ và xuất bản preview nhẹ (540x960)
& $python $runner --book $book --episode $episode --stage post-production --preview --confirm-clips --resume

# Chạy trọn luồng hậu kỳ và xuất bản nháp đủ độ phân giải (1080x1920, 30 FPS) để duyệt
& $python $runner --book $book --episode $episode --stage post-production --resume
```

*(Nếu chưa chạy `--preview --confirm-clips` trước đó, thêm `--confirm-clips` vào lệnh render full draft.)*

### 3. Bảng ánh xạ `--stage` và các script CLI riêng lẻ

Mỗi công đoạn có thể chạy qua `scripts/run_pipeline.py --stage <tên>` hoặc gọi trực tiếp script tương ứng:

| `--stage` | CLI riêng | Đầu ra chính trong thư mục tập |
| --- | --- | --- |
| `check-assets` | `scripts/01_check_assets.py` | `previews/preflight/asset_manifest.json`, `asset_report.md` (hoặc `output_videos/_preflight/` khi không truyền `--book`) |
| `voiceover` | `scripts/02_generate_voiceover.py` | `audio/voiceover.mp3`, `voiceover.wav`, `voiceover_timestamps.json`, cache `audio/segments/` |
| `probe-clips` | `scripts/03_probe_clips.py` | `clip_manifest.json`, `previews/clips/*.png` |
| `timeline` | `scripts/04_build_timeline.py` | `timeline.json` |
| `subtitles` | `scripts/05_generate_subtitles.py` | `subtitles/subtitles.srt`, `subtitles.ass`, `subtitle_report.json` |
| `mix-audio` | `scripts/06_mix_audio.py` | `audio/music_mix.wav`, `ambience_mix.wav`, `sfx_mix.wav`, `final_audio.wav`, `audio_report.json` |
| `render` | `scripts/07_render_video.py` | `renders/preview.mp4` (khi có `--preview`) hoặc `renders/draft.mp4` |
| `qc` | `scripts/08_quality_check.py` | `qc_report.json`, `qc_report.md`, `previews/draft/*.png` |
| `post-production` | `scripts/run_pipeline.py` | Chạy tuần tự 8 bước trên và lưu checkpoint |
| `export` | `scripts/run_pipeline.py` | Xuất `episode_001_final.mp4`, `episode_001_publishing.md`, `episode_001_qc_report.md` sang `output_videos/<book_slug>/` |

### 4. Kiểm tra QC, Phê duyệt Review ID và Export Final

```powershell
# Đọc báo cáo QC và lấy review_id của bản full draft
Get-Content -Encoding UTF8 "$ep/qc_report.md"
$reviewId = (Get-Content -Raw -Encoding UTF8 "$ep/qc_report.json" | ConvertFrom-Json).review_id

# Mở video draft và thư mục khung hình QC để tự rà soát hình & tiếng
Invoke-Item "$ep/renders/draft.mp4"
Invoke-Item "$ep/previews/draft"

# Export sau khi duyệt (Quality Mode)
& $python $runner --book $book --episode $episode --stage export --approve-final --review-id $reviewId

# Hoặc Export trong Fast Mode sau khi đã xác nhận kiểm tra hình, tiếng, nguồn và bản quyền
& $python $runner --book $book --episode $episode --stage export --reviewed --review-id $reviewId
```

Nếu thay đổi `script.json`, `edit_plan.json`, `publishing.md` hoặc clip sau khi render, hệ thống tự vô hiệu hóa `review_id` cũ: phải chạy lại `--stage post-production --resume` để tạo bản nháp mới, lấy `review_id` mới, và thêm `--overwrite-approved` nếu chủ đích ghi đè video final đã xuất trước đó.

### 5. Resume và Cache

- `--resume`: đối chiếu SHA-256 của đầu vào (`script.json`, `edit_plan.json`, clips, nhạc/SFX/bìa, cấu hình, font, mã nguồn `penguin_video/*.py`) và đầu ra trước đó; tự động bỏ qua các bước còn hợp lệ và tự chạy lại các bước có đầu vào thay đổi.
- `--force`: bỏ qua checkpoint và cache segment giọng đọc, bắt buộc tổng hợp/chạy lại từ đầu.

## Tham chiếu cấu hình (`config/video_settings.json`)

Có thể truyền `--config path/to/custom.json` khi chạy CLI hoặc đặt `video_settings.json` riêng trong thư mục tập (không được ghi đè `paths` và `tools` ở mức tập).

| Nhóm | Các khóa chính và ý nghĩa |
| --- | --- |
| `video` | `width` (1080), `height` (1920), `fps` (30), `target_min_s` (50), `target_max_s` (70), `crf` (19), `preset` (`medium`), `crop_policy` (`pad` hoặc `crop` — `crop` đòi hỏi `crop_approved: true` trong `edit_plan.json`), `fade_in_s`, `fade_out_s`. |
| `preview` | `scale` (0.5 → 540×960), `crf` (23), `preset` (`veryfast`). |
| `voice` | `provider` (`edge` hoặc `external`), `voice_id` (`vi-VN-HoaiMyNeural`), `rate` (`-5%`), `pitch` (`+0Hz`), `volume` (`+0%`), `pause_ms`, `segmentation` (`scene`/`sentence`), `retries` (3), `timeout_s` (40). |
| `audio` | `sample_rate` (48000), `music_gain` (0.24), `speech_music_gain` (0.14), `sfx_gain` (0.15), `ambience_gain` (0.12), `loudness_lufs` (-15), `true_peak_db` (-1.5), `music_fade_s` (0.6), `ducking` (`threshold`, `ratio`, `attack_ms`, `release_ms`). |
| `subtitles` | `font` (`Arial`), `font_dir` (`assets/fonts`), `font_size` (56), `outline` (3), `shadow` (1), `primary_color` (`#F5EFE6`), `highlight_color` (`#EBC17E`), `outline_color` (`#222027`), `safe_area`, `max_chars` (32), `max_lines` (2). |
| `timeline` | `transition` (`cut`/`crossfade`), `overlap_s` (0.3), `max_crossfade_s` (0.5), `min_speed` (0.85), `max_hold_s` (0.35). |
| `tools`, `cache`, `paths` | Tên/đường dẫn `ffmpeg` & `ffprobe`, bật/tắt `cache.enabled`, đường dẫn mặc định `workspace`, `output_videos`, `output_videos/_preflight`. |

### Dùng bản thu giọng ngoài (`external`)

Đặt `voice.provider` thành `"external"`, ghi đường dẫn file thu trong `voice.path` và file mốc thời gian đo thực tế trong `voice.timing_path` (định dạng JSON gồm `script_revision` và mảng `scenes` liên tiếp phủ trọn bản thu; hỗ trợ `boundaries` chi tiết hoặc để trống `[]` nếu chỉ có mốc theo cảnh).

## Khắc phục lỗi thường gặp (Troubleshooting)

| Hiện tượng | Nguyên nhân & Cách xử lý |
| --- | --- |
| Thiếu `ffmpeg`, `ffprobe` hoặc filter (`ass`, `xfade`, `sidechaincompress`) | Đặt `ffmpeg.exe`/`ffprobe.exe` bản Windows Essentials vào `.tools/` hoặc cấu hình `PENGUIN_FFMPEG` / `PENGUIN_FFPROBE`, rồi chạy lại `scripts/01_check_assets.py`. |
| Edge TTS lỗi mạng / ngắt kết nối | Chạy lại với `--resume` (tận dụng segment đã cache). Nếu mạng không ổn định hoặc bị chặn, nhập bản thu giọng ngoài qua `voice.provider: "external"` + `voice.path` + `voice.timing_path`. |
| `needs_clips` hoặc báo thiếu giây hình ảnh | Kiểm tra thông báo lỗi để biết `scene_id` và số giây thiếu; tạo clip dài hơn trên Muse hoặc bổ sung `broll` đã xác nhận `rights` vào `edit_plan.json`, sau đó chạy lại với `--confirm-clips --resume`. |
| Cảnh báo quyền nhạc / SFX hoặc thiếu file âm thanh | Nhạc/SFX không có `rights: "approved"` (hoặc `"original"`/`"licensed"`) sẽ bị bỏ qua kèm cảnh báo. Hãy xác minh bản quyền thương mại rồi cập nhật `edit_plan.json`. |
| Lỗi `review_id` không khớp hoặc từ chối ghi đè file final | Nội dung đầu vào đã đổi sau lần QC trước hoặc `episode_XXX_final.mp4` đã tồn tại. Hãy chạy lại `--stage post-production --resume`, đọc `review_id` mới từ `qc_report.json` và dùng `--overwrite-approved` nếu muốn thay bản final cũ. |
| Lỗi `PermissionError` trên `.pytest_cache` / `AppData\Local\Temp` khi chạy pytest | Dùng cờ `-p no:cacheprovider --basetemp <thư_mục_ghi_được>` (hoặc chạy ngoài sandbox bị khóa ACL). |

## Quy trình chạy thử Pilot: Phương pháp học Simon

- Thư mục đầu vào thực tế là `input_books/phuong-phap-simon/` (lưu ý: slug trên đĩa là `phuong-phap-simon`, khớp với bìa *Phương pháp Simon*, thay vì `phuong-phap-hoc-simon`), gồm `cover.png`, `muc_luc_01.webp`–`03.webp` và `book_content.txt`.
- Tập `workspace/phuong-phap-simon/episode_001/` hiện đang có sẵn `book_analysis.md`, `script.md`, `script.json`, `storyboard.md`, `muse_prompts.md`, `edit_plan.json`, `publishing.md` (ở trạng thái `awaiting_prompt_approval` trong `production_state.json`) và 9 clip `clips/scene_01.mp4`–`scene_09.mp4`.
- **Các bước hoàn thiện tập pilot:**
  1. Kiểm tra lại `storyboard.md`, `muse_prompts.md` và đối chiếu 9 clip trong `clips/` với storyboard; khi đồng ý, cập nhật mốc duyệt prompt (`approved_prompt_revision: 1`, `status: "awaiting_muse_clips"`) qua Antigravity / Skill.
  2. Xác nhận bản quyền thương mại cho nhạc nền (`assets/music/02_cozy_lofi_night.mp3.wav`) và SFX (`assets/sfx/*.mp3.mp3`) trong `edit_plan.json` (chuyển từ `unverified_requires_user_check` sang `approved` hoặc thay bằng tài nguyên có giấy phép rõ ràng).
  3. Chạy kiểm tra clip và hậu kỳ preview:
     ```powershell
     & ./.venv/Scripts/python.exe scripts/run_pipeline.py --book phuong-phap-simon --episode episode_001 --stage probe-clips
     & ./.venv/Scripts/python.exe scripts/run_pipeline.py --book phuong-phap-simon --episode episode_001 --stage post-production --preview --confirm-clips --resume
     ```
  4. Chạy full review draft, xem `qc_report.md` / `renders/draft.mp4`, sau đó export bản final bằng `review_id`.

## Kiểm thử & Giới hạn hiện tại (Known Limitations)

```powershell
& ./.venv/Scripts/python.exe -m pytest -q
```

- **Trạng thái kiểm chứng:** Bộ kiểm thử tự động kiểm tra đầy đủ đường dẫn Unicode, cấu hình, schema (MODE A & MODE B), voiceover cache/retry (mock Edge TTS), phân tích âm thanh cục bộ & chống bịa transcript (synthetic fixtures), clip inspection, timeline continuity/slowdown/hold/B-roll, phụ đề ASS/SRT tiếng Việt, audio mixing/master preservation, render MP4 H.264/AAC, QC và các cổng duyệt/bảo vệ file final.
- **Tùy chọn cài thêm cho MODE B (Audio-first đầy đủ ASR & BPM cục bộ, không dùng paid API):**
  ```powershell
  & ./.venv/Scripts/python.exe -m pip install -r requirements-audio.txt
  ```
- **Lưu ý bản quyền sound:** Khi dùng MODE B, luôn kiểm tra quyền sử dụng thương mại/TikTok của file âm thanh gốc trước khi đăng video.

## Quy trình nhanh MODE B (Audio-first — Xây kênh từ sound có sẵn)

1. Đặt file âm thanh (`.mp3`, `.wav`, `.m4a`, …) vào `input_audio/` (hoặc gửi đường dẫn trực tiếp).
2. Nhắn Agent trong Antigravity:
   > “Chạy MODE B với file âm thanh `<đường_dẫn_sound>` cho project `<ten-du-an>` (`episode_001`).”
3. Agent tự chạy `scripts/00_analyze_audio.py` → xuất `audio_analysis.json`, `transcript.srt` (nếu có ASR/transcript), `emotional_arc.json`, thiết kế `storyboard.md`, `scene_plan.json` và `muse_prompts.md` (gồm Image Prompt + Video Prompt tiếng Anh copy trực tiếp + danh sách ảnh tham chiếu).
4. Tạo từng clip trên Muse AI (tỷ lệ 9:16, tắt âm thanh gốc), lưu thành `workspace/<ten-du-an>/episode_001/clips/scene_01.mp4`, `scene_02.mp4`, … rồi nhắn Agent hậu kỳ:
   > “Đã có đủ clip Muse cho `<ten-du-an>/episode_001`. Chạy hậu kỳ MODE B và xuất bản review.”
5. Agent chạy `scripts/run_pipeline.py --project <ten-du-an> --episode episode_001 --stage post-production --confirm-clips --resume`, tạo `edit_timeline.json`, `renders/draft.mp4` và `quality_report.md`; sau khi bạn duyệt `review_id`, xuất ra `output_videos/<ten-du-an>/episode_001/final_video.mp4`.

*(Chi tiết hợp đồng và tiêu chí duyệt clip xem tại [audio_first_workflow.md](.agent/skills/penguin-book-video/references/audio_first_workflow.md).)*
- **Giới hạn đã biết:**
  - Việc tổng hợp Edge TTS trực tiếp phụ thuộc kết nối mạng tới dịch vụ Microsoft Edge TTS; nếu môi trường ngoại tuyến hoặc bị chặn kết nối, cần dùng bản thu ngoài (`voice.provider: "external"`).
  - Trong `assets/backgrounds/`, cả 10 ảnh gốc đều có dấu sao nhỏ của Gemini ở góc dưới phải (được giữ nguyên để tôn trọng tài nguyên gốc).
  - 5 file nhạc nền và 4 file SFX trong kho hiện chưa có hồ sơ xác minh quyền dùng thương mại/affiliate.
  - Khi nguồn giọng ngoài chỉ có mốc theo cảnh (không có `boundaries`), phụ đề hiển thị theo câu/cảnh và cần người dùng nghe kiểm tra thực tế trên `draft.mp4`.

# Muse AI handoff

Do not assume API access, image count, clip duration, native audio or lip-sync. Check user-provided capability settings, or prepare conditional instructions for multi-reference and single-reference workflows. Use exact asset filenames and clearly distinguish required vs optional uploads. Do not include copyrighted book text in external prompts. Keep English prompt copyable, with separate Vietnamese explanation, narration and target seconds.

## Each scene (one requested clip)
- ID `scene_01`, purpose/beat, approximate target duration, narration slice (Vietnamese, not inside prompt), delivery notes, background ID/path, character ID/path (null for B-roll), cover reference if relevant.
- Shot scale and subject placement, one main action, subtle secondary/ambient motion, camera move, matched lighting, start/end pose and continuity with previous scene, sound suggestion. Avoid incompatible motions in one short clip. State whether direct-to-camera beak movement is desired. Never ask for text rendering, fabricated book covers or audio dialogue by default.
- Output filename `clips/scene_01.mp4`; if regenerated use same canonical filename only after backing up prior take and checking revision. If duration not known, label requested duration provisional and specify how to split without losing narrative.

## Copyable English structure
```
Vertical 9:16, hand-drawn 2D cozy lo-fi anime animation. [Shot duration if supported.] Use the supplied [background] as the exact environment reference and [character] as the exact mascot reference. [Omit mascot for B-roll.]
[Framing, position, action and facial nuance. Describe correct seat orientation and perspective.] [Subtle ambient motion, lighting and camera.] [Start pose and end pose; visual continuity.]
Preserve the supplied character identity, moderately chubby proportions, cream cable-knit turtleneck, round dark-rimmed glasses, orange beak and feet, linework and muted earthy colors. [For B-roll, preserve environment only.]
Avoid redesign, extra limbs, deformed glasses, flicker, abrupt motion, shaky camera, style changes, added captions, logos, and new text. No audible dialogue; narration will be added in post.
```
If no negative-prompt field exists, keep the avoidance lines in the main prompt. Do not ask to erase source marks.

## Example (illustrative, not book evidence)
Scene 01, BG01 + CH03, 6 s provisional, medium close-up; worried penguin beside rainy study desk. Narration: “Có những tối, mở sách ra rồi mà đầu mình vẫn đầy những chuyện khác.”

English: Vertical 9:16 hand-drawn cozy lo-fi anime animation. Use the supplied rainy study and anxious penguin as exact references. Medium close-up from a natural seated angle beside the wooden desk, face slightly left of center. Penguin looks down, gently fidgets with flippers, then breathes out; eyelids blink once. Raindrops slide down the window, warm lamp light touches sweater, soft blue night beyond glass. Slow subtle push-in, stable composition. End on lowered gaze. Preserve original proportions, dark round glasses, cream cable-knit sweater, orange beak and feet; no extra limbs, flicker, drastic expression change, added text or dialogue.

VI: Tải BG01 và CH03 nếu Muse nhận hai ảnh; nếu chỉ nhận một ảnh, dùng keyframe ghép đúng phối cảnh đã duyệt. Tạo clip khoảng 6s nếu hỗ trợ, không thoại; lưu scene_01.mp4. Nếu chỉ tạo được clip ngắn hơn, thông báo để chia shot hoặc bổ sung B-roll.

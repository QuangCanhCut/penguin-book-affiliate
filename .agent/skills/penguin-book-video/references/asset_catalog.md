# Existing repository assets

Resolve actual filenames in `assets/character/` and `assets/backgrounds/` by listing files; prefer exact names below. Character names are those of the delivered PNG set; the local repository may use Vietnamese names instead. Map by numeric prefix and inspect if ambiguous. Do not silently pick an incorrect image or assume alpha channel. Background names match the user's repository screenshot; accept verified .webp equivalents if present. Record actual paths relative to repository in every scene.

| ID | Character PNG reference | Emotion |
|---|---|---|
| CH01 | 01_exhausted_overwhelmed.png | Kiệt sức, áp lực, gục đầu |
| CH02 | 02_melancholic_lonely.png | Cô đơn, buồn, thu mình |
| CH03 | 03_anxious_overthinking.png | Lo âu, suy nghĩ nhiều |
| CH04 | 04_shocked_realization.png | Bất ngờ, nhận ra |
| CH05 | 05_focused_curious.png | Đọc sách, tập trung |
| CH06 | 06_hopeful_relieved.png | Hy vọng, nhẹ nhõm |
| CH07 | 07_warmly_encouraging.png | Động viên, an ủi |
| CH08 | 08_peaceful_content.png | Ôm sách, bình yên |

| ID | Background PNG | Suggested role / composition |
|---|---|---|
| BG01 | 01_ban_hoc_dem.png | Deadline, rumination; rainy blue outside, amber desk lamp; chair back can occlude character |
| BG02 | 02_quan_cafe_mua.png | Reflection; rainy café window, table foreground, tea/coffee B-roll |
| BG03 | 03_thu_vien_am_ap.png | Insight/book reading; armchair right, warm shelf lighting |
| BG04 | 04_phong_ngu_dem.png | Insomnia/solitude; moonlit bedroom; use bed-edge pose or B-roll |
| BG05 | 05_ban_hoc_nang_sang.png | Study, new habits; sunlit desk, plants, chair right |
| BG06 | 06_ban_cong_hoang_hon.png | Peer pressure/future; sunset, balcony chair right; respect rail depth |
| BG07 | 07_can_bep_am_ap.png | Small routines, morning; kitchen countertop, steam/food B-roll or appropriate pose |
| BG08 | 08_tram_xe_buyt_mua.png | Waiting, uncertainty; lit bench under shelter, rain outside |
| BG09 | 09_cong_vien_mua_thu.png | Acceptance/hope; park bench right, leaves, golden light |
| BG10 | 10_tau_dien.png | Growth/time; train seat by window, warm sunset, continuity of moving exterior |

Emotion suggestions: CH01–03 suit BG01/04/08/10; CH04–05 suit BG03/05/01; CH06–08 suit BG03/05/06/07/09. Treat these as recommendations, not restrictions. Prefer 2–4 distinct backgrounds per episode; repeat a setting to preserve continuity. B-roll can omit character.

Inventory `assets/music/` and `assets/sfx/` by actual files, record allowed commercial use/source; never assume “free” equals affiliate use permitted. Book cover: use verified user-supplied or authorized actual edition cover, store in episode `keyframes/` or a separate approved asset path. If absent, flag for user, do not invent. Preserve visible source/provenance marks in originals; where clean licensed assets are needed, obtain permitted originals rather than silently stripping marks. No asset files are bundled here because the user already has them.

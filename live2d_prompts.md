# 汎用・高稼働Live2Dパーツ分け プロンプト完全ガイド（Google AI Studio / Gemini API 用）

どんなアニメ調立ち絵・VTuberイラストにも使い回せる、**高稼働Live2D（大角度XYZ回転・細かい表情・多層物理揺れ・乗算影・回り込みパーツ対応）** のための汎用プロンプト体系です。

---

## 0. 全体ワークフロー（どんなイラストでも使える2段階設計）

1. **前処理（背景統一＋高解像度クロップ）**
   - 元画像をキャラの色と被らない純色クロマキー背景（`{BG_HEX}`）に合成する。
     - 紫・ピンク・青・白・赤系キャラ → **ネオングリーン `#00FF00`**
     - 緑・エメラルド・黄色系キャラ → **ネオンマゼンタ `#FF00FF`**
   - 細かいパーツ用に、元画像から **正方形（1:1）の拡大クロップ** を用意し、切り出し座標 `(x0, y0, size)` を控える：
     - `face_zoom`（顔アップ 1:1）：目・眉・口・鼻・チーク・耳
     - `head_crop`（頭部全体 1:1）：前髪細分化・横髪・もみあげ・後ろ髪・帽子・髪飾り
     - `upper_crop`（上半身 1:1）：ケープ/ジャケット表裏・腕関節・手・胸/腹部・腰リボン
     - `lower_crop`（下半身 1:1）：スカート表裏・左右別の脚・靴/ブーツ（**※縦長立ち絵では横幅より大きい1:1サイズを取り、左右をクロマキー色で余白パディングして `upper_crop` と腰回りを20%以上オーバーラップさせ、足先まで見切れないよう下端に合わせる**）
     - `full_body`（全身 9:16等）：ロングヘア・羽/尻尾・安全フィルタ対策の全身参照

2. **Step 1（任意・自動化向け）：キャラ解析メタプロンプト**
   - 任意の立ち絵を Gemini に見せて、そのキャラ固有のパーツ一覧＋Zオーダー＋個別プロンプトを JSON で自動設計させる。

3. **Step 2：パーツ画像生成（Nano Banana 3 / Gemini Image API）**
   - 下の **共通マスターテンプレート** ＋ **汎用パーツ辞書（全70+パーツ）** を使って各パーツを生成。
   - **Temperature: `0.2〜0.35`**（位置ズレ・画風ブレ防止）。

---

## 0.5. Step 0（任意・推奨）：元絵の画風・表情そのまま「Live2D用 Aポーズ」に変換するプロンプト

腕を上げて襟や胸に重なっているポーズ・脚をクロスしているポーズの立ち絵は、**パーツ分けの前に一度Aポーズ（正面・両腕を25〜35°開いた自然な立ち姿）へ整えておく**と、ケープ・胴体・腕・脚の重なりが解消され、Live2Dの可動域とパーツ分け精度が劇的に上がります。

```text
Redraw the character from the reference illustration in a clean, neutral front-facing Live2D rigging A-pose (standing reference sheet pose) on a flat solid pure {BG_HEX} chroma-key background.

STRICT PRESERVATION RULES:
1. EXACT ART STYLE & IDENTITY: Preserve the EXACT anime art style, lineart weight, brush texture, color palette, shading, and rendering quality of the reference image.
2. EXACT FACE & EXPRESSION: Keep the character's EXACT face, eye shape/color, eyelashes, eyebrows, blush, and facial expression unchanged.
3. EXACT DESIGN & DETAILS: Keep the EXACT hairstyle, hair split/gradient colors, hat, ribbons, ornaments, embroidery, patterns, buttons, lace, ruffles, tights pattern, shoes/boots, and wings/accessories with 100% fidelity. Do NOT redesign or simplify any outfit details.
4. CLEAN LIVE2D A-POSE:
   - Stand facing directly forward (front view, symmetrical upright posture).
   - Lower BOTH arms naturally and angle them gently outward at about 25-35 degrees away from the torso/skirt in a relaxed A-pose, with relaxed open palms/fingers, so that NEITHER arm nor hand overlaps the collar, cape, torso, waist ribbon, or skirt.
   - Stand both legs naturally straight and slightly apart (not crossed, not twisted), feet planted cleanly facing forward.
   - Full body centered from head to toe with comfortable margin inside the canvas (do not crop the hat, wings, hands, or shoes).
5. CLEAN CHROMA KEY: Place the character on a 100% flat solid pure {BG_HEX} background with NO shadows, NO floor, NO gradients, and NO extra objects.
```

---

## 1. Step 1：任意イラストからパーツ設計JSONを自動生成するメタプロンプト

Google AI Studio（テキスト/マルチモーダルモデル）に**任意の立ち絵画像**と一緒に以下を貼ると、そのキャラ専用のパーツ分け計画（前後関係・回り込み・影を含む）を自動出力します。

```text
You are a senior Live2D Cubism rigger and art-separation director.
Analyze the attached character illustration and design a COMPLETE, high-articulation (高稼働) Live2D parts separation plan (typically 50–80 layers) supporting large XYZ head/body rotation, full facial expressions, layered hair physics, articulated limbs, separate Multiply cast shadows, and 3D wrap-around parts not visible in the neutral front pose.

Output strictly valid JSON with this schema:
{
  "chroma_key_hex": "#00FF00 or #FF00FF (choose whichever has ZERO overlap with the character's palette)",
  "recommended_crops": {
    "face_zoom": "normalized [x, y, size] square covering eyes, mouth, ears",
    "head_crop": "normalized [x, y, size] square covering entire head, hat, twintails",
    "upper_crop": "normalized [x, y, size] square covering shoulders, cape/jacket, arms, waist",
    "lower_crop": "normalized [x, y, size] square covering skirt/pants, legs, shoes"
  },
  "layers_front_to_back": [
    {
      "id": "001_part_id",
      "name_jp": "日本語レイヤー名",
      "category": "face|eye|mouth|hair|accessory|upper_body|arm|lower_body|leg|back|wraparound|shadow",
      "crop_source": "face_zoom|head_crop|upper_crop|lower_crop|full_body",
      "blend_mode": "normal|multiply|add",
      "occlusion_note": "Why this layer sits at this Z-order (e.g., forearm in front of cape, upper arm behind cape)",
      "part_task": "Exact English instruction describing ONLY what to isolate or newly generate",
      "inpaint_instruction": "Exact English instruction for completing occluded areas or wrap-around geometry"
    }
  ]
}

CRITICAL RIGGING RULES TO ENFORCE:
1. Split any limb/clothing that crosses in front AND behind another garment into separate foreground and background layers (e.g., hand/forearm in front of cape/coat vs upper arm behind cape/coat). Split arms into upper arm vs forearm/hand with rounded elbow overlaps, and split LEFT and RIGHT legs and shoes onto separate layers.
2. Always separate face skin base from neck (neck sits behind collar/cape and extends far upward behind chin and downward behind collar/collarbones). Inpaint hidden underarm/armpit and torso side areas so raising arms or twisting never reveals gaps.
3. Split eyes into VIEWER'S LEFT / RIGHT x (eyebrow, eyelid crease, upper eyelash, lower eyelash/under-eye, eye highlights [add], pupil core, iris base, sclera). CRITICAL: Reconstruct every iris as a COMPLETE, UNBROKEN FULL OVAL/ELLIPSE (paint the full rounded top arc hidden behind the upper eyelashes so the top is NEVER cut off or flattened), and expand every sclera generously larger than the visible eye opening (above upper lash, below lower lash, and wider at corners) for gapless Live2D clipping.
4. Split mouth into (upper lip line, lower lip line, upper teeth, lower teeth if visible, tongue, inner mouth cavity).
5. Split nose (with subtle nose shadow) and cheek blush (multiply) onto separate layers for 3D X-axis parallax.
6. Split hair into fine physics clusters (center/left/right bangs, top crown & upper-side scalp hair above the bangs/air-intakes connecting toward twintails/side-tails, left/right side locks, temple/sideburn wrap-around hair, standalone ahoge/stray hair, Add-blend glossy hair highlight ring, hairpins/ribbons separate from hair, multi-layer back hair).
7. Include unseen X-rotation wrap-around parts: left/right ears (even if hidden by hair), inner collar/cape/coat/skirt lining, torso side wrap-around, and wing/tail roots.
8. Include separate Multiply cast-shadow layers (bangs on face, chin on neck, collar/cape on torso, waist ribbon/belt on skirt, skirt hem on upper legs).
9. CROP BOXES (`recommended_crops`): Each crop is a square of pixel side `size = size_norm * min(width, height)` (`size_norm` up to 1.3–2.5 on tall images with chroma-key side padding). `lower_crop` MUST reach the very bottom of the shoes/feet and overlap generously (~20%) with `upper_crop` around the waist.
10. NEUTRAL 2D GAME-ART TERMINOLOGY: Always use neutral all-ages 2D sprite terms (e.g., "upper leg segment", "decorative leg strap", "inner skirt back fabric") instead of words that can trigger false-positive safety filters ("bare", "garter", "harness", "suspender", "underside cavity").
11. BACK HAIR SEPARATION: For any back-hair / rear-head base layer (`hair_back`), explicitly instruct to COMPLETELY ERASE all front bangs, cheek-framing side locks, and hair accessories so only the rear-head dome and nape hair remain.
```

---

## 2. Step 2：共通マスターテンプレート（全イラスト汎用）

以下の3種類のテンプレートに、セクション3の `{PART_TASK}` / `{INPAINT_INSTRUCTION}` を差し込んで使用します。

### テンプレートA：通常パーツ切り抜き・補完用（クロマキー背景）
```text
Edit the reference character illustration for professional high-articulation Live2D rigging parts separation.
Target Part: {PART_TASK}

STRICT RULES:
1. EXACT POSITION LOCK: Keep the EXACT same framing, canvas position, pixel alignment, scale, proportions, perspective, art style, lineart weight, brush texture, colors, and shading as the reference image. Do NOT recenter, zoom, crop, shift, tilt, or resize the target part.
2. CLEAN CHROMA KEY: Completely erase ALL other parts of the character and replace every erased area with the exact same flat solid pure {BG_HEX} background as the reference image.
3. NO BACKGROUND ARTIFACTS: No drop shadows, no ambient occlusion bleeding onto the {BG_HEX} background, no gradients, no vignette, no extra objects.
4. OCCLUSION & WRAP-AROUND: {INPAINT_INSTRUCTION}
```

### テンプレートB：乗算影（Multiply）レイヤー用（純白背景 `#FFFFFF`）
```text
Edit the reference character illustration to generate a standalone Multiply-blend cast shadow layer for Live2D rigging.
Shadow Target: {SHADOW_TASK}

STRICT RULES:
1. EXACT POSITION LOCK: Keep the EXACT same framing, canvas position, and scale as the reference image. Do NOT move or resize anything.
2. PURE WHITE BACKGROUND: Output ONLY the soft anime-style cast shadow painted in subtle cool shadow tones matching the illustration's shadow palette on a 100% pure flat solid white (#FFFFFF) background.
3. SHADOW ONLY: Completely remove all lineart, base colors, skin/cloth textures, highlights, and the chroma-key background. Every pixel outside the shadow must be pure #FFFFFF white so the image can be set directly to Multiply (乗算) blend mode in Photoshop / Live2D.
```

### テンプレートC：加算ハイライト（Add / Screen）レイヤー用（純黒背景 `#000000`）
```text
Edit the reference character illustration to generate a standalone Add/Screen-blend highlight layer for Live2D rigging.
Highlight Target: {HIGHLIGHT_TASK}

STRICT RULES:
1. EXACT POSITION LOCK: Keep the EXACT same framing, canvas position, and scale as the reference image.
2. PURE BLACK BACKGROUND: Output ONLY the bright specular highlights / sparkles / glossy hair angel-ring / eye catchlights on a 100% pure flat solid black (#000000) background.
3. HIGHLIGHT ONLY: Completely remove all lineart, base colors, shadows, and chroma-key background so the image can be set directly to Add (加算) or Screen (スクリーン) blend mode.
```

### テンプレートD：後ろ髪ベース（後頭部・襟足）用 —「前髪抜き参照」テクニック
通常の `head_crop` をそのまま渡すと、画像モデルが前髪や横髪のシルエットを残しがちです。**すでに生成した前髪・横髪・髪飾りの領域を参照画像から先に消去し（おでこ部分は `顔ベース` の肌色で埋めた「前髪なし参照画像」を作成）**、その画像に対して以下を実行すると前髪の映り込みを根本から防げます（GUIツールの「前髪抜き参照で後ろ髪生成」ボタンで自動化されています）。

```text
Generate a Live2D BACK-OF-HEAD hair base layer that sits BEHIND the character's face, ears, and neck.
NOTICE: All front bangs and cheek side locks have ALREADY been removed from the reference image.

STRICT RULES:
1. EXACT POSITION LOCK: Keep the exact same head position, scale, and framing as the reference image. Do NOT recenter or resize.
2. MATCH HAIR COLOR & STYLE: Match the exact hair color, shading, and anime lineart style of the hair/twintails in the reference image.
3. REAR HAIR ONLY (NO FRONT BANGS): Draw ONLY the smooth rounded rear-of-head hair dome (wrapping cleanly around the back of the head contour) and soft lower nape hair behind the neck. Do NOT draw any front bangs, forehead hair strands, hairpins, ribbons, twintails, or cheek-framing side locks.
4. CLEAN CHROMA KEY: Completely remove the face, eyes, mouth, neck, body, clothes, twintails, and ribbons, replacing every other area with flat solid pure {BG_HEX}.
5. INTERIOR SHADING: {INPAINT_INSTRUCTION} Paint the area behind the face/forehead as a clean, smooth, softly shaded rear-hair interior with zero bang tips.
```

---

## 3. 汎用・高稼働Live2D 標準パーツプロンプト辞書（全70+パーツ）

> **左右表記の注意**：画像生成AIは「キャラ視点の左右」を混同しやすいため、プロンプト内では必ず **`VIEWER'S LEFT`（向かって左）** / **`VIEWER'S RIGHT`（向かって右）** で指定するのが鉄則です。

---

### 【A. 目・眉（左右別 × 各8層 ＝ 16パーツ）】推奨入力：`face_zoom` (1:1)

| パーツ名 | PART_TASK | INPAINT_INSTRUCTION |
|---|---|---|
| **眉（向かって左 / 右）** | `Isolate ONLY the single eyebrow on the VIEWER'S LEFT [or RIGHT] side.` | `Naturally complete the full smooth eyebrow stroke where occluded by bangs.` |
| **二重線（左 / 右）** | `Isolate ONLY the thin upper eyelid crease line (double-eyelid line) above the eye on the VIEWER'S LEFT [or RIGHT] side.` | `Complete the subtle crease arc cleanly if partially covered by bangs.` |
| **上まつ毛（左 / 右）** | `Isolate ONLY the upper eyelash line (thick lash arc and lash tips) of the eye on the VIEWER'S LEFT [or RIGHT] side. Erase sclera, iris, pupil, lower lash, and skin.` | `Keep crisp lineart matching the original stroke width; complete any tiny lash tip hidden behind bangs.` |
| **下まつ毛・涙袋（左 / 右）** | `Isolate ONLY the delicate lower eyelash line and subtle lower-lid/under-eye line of the eye on the VIEWER'S LEFT [or RIGHT] side.` | `Keep clean delicate lineart only.` |
| **瞳孔（左 / 右）** | `Isolate ONLY the central dark pupil core inside the iris of the eye on the VIEWER'S LEFT [or RIGHT] side (for pupil dilation and eye physics).` | `Keep clean oval pupil core without white catchlights or outer iris ring.` |
| **虹彩ベース（左 / 右）** | `Isolate and complete the FULL UNBROKEN OVAL colored iris disc of the eye on the VIEWER'S LEFT [or RIGHT] side, WITHOUT white specular catchlights, eyelashes, or dark central pupil.` | `CRITICAL: Reconstruct the ENTIRE smooth rounded top arc of the oval/ellipse iris occluded behind the upper eyelashes so it forms a complete, unbroken full oval (NEVER cut off or flat at the top), and fill the center cleanly so the separate pupil layer can dilate and track freely.` |
| **瞳ハイライト（左 / 右）** | *(テンプレートC・黒背景推奨 / または通常)* `Isolate ONLY the bright white/pastel specular catchlights and sparkles inside the eye on the VIEWER'S LEFT [or RIGHT] side.` | `Keep sharp glowing catchlights for independent Live2D jelly/bounce physics.` |
| **白目（左 / 右）** | `Isolate ONLY the white sclera (eyeball white shape with soft upper eyelid shadow gradient) of the eye on the VIEWER'S LEFT [or RIGHT] side, expanded into a slightly LARGER smooth eyeball-white shape.` | `Completely remove the iris, pupil, highlights, and eyelashes. Expand the white sclera generously BEYOND the visible eye opening (extend upward behind the upper eyelash, downward slightly past the lower lash, and slightly wider at both corners) so Live2D eye-tracking clipping and blinking never expose gaps.` |

---

### 【B. 口・鼻・頬・顔輪郭・首・耳（13パーツ）】推奨入力：`face_zoom` (1:1)

| パーツ名 | PART_TASK | INPAINT_INSTRUCTION |
|---|---|---|
| **口_上唇ライン** | `Isolate ONLY the upper lip / upper mouth outline curve of the character's mouth.` | `Erase lower lip, teeth, tongue, inner mouth, and skin.` |
| **口_下唇ライン** | `Isolate ONLY the lower lip / bottom mouth outline curve (and subtle lower-lip gloss if present).` | `Erase upper lip, teeth, tongue, inner mouth, and skin.` |
| **口_上の歯** | `Isolate ONLY the white upper teeth strip inside the mouth.` | `Extend slightly upward by a few pixels so it masks cleanly inside the mouth opening during lip-sync.` |
| **口_下の歯** | `Isolate or generate ONLY a clean subtle white lower teeth strip inside the lower mouth for wide open vowel expressions.` | `Keep soft and understated matching the art style.` |
| **口_舌** | `Isolate ONLY the pink tongue inside the mouth.` | `Complete the tongue smoothly downward/inward slightly for open-mouth animation.` |
| **口_口内奥** | `Isolate ONLY the darker inner mouth cavity behind the teeth and tongue.` | `Remove teeth, tongue, and outer lip line; fill the full inner mouth shape smoothly with matching warm shadow color.` |
| **鼻（X回転視差用）** | `Isolate ONLY the tiny nose line/dot and its subtle tiny nose shadow.` | `Keep exact scale and position so it can shift horizontally for strong 3D head-turn parallax.` |
| **頬チーク（通常）** | *(テンプレートB・乗算推奨)* `Generate ONLY the soft rosy cheek blush gradients on both cheeks (and nose bridge blush if present).` | `No lineart, smooth soft airbrush gradient on pure white.` |
| **顔ベース（輪郭のみ）** | `Isolate ONLY the character's head/face skin base (complete smooth oval head from forehead to chin jawline), WITHOUT eyes, eyebrows, eyelashes, nose, mouth, cheek blush, ears, earrings, hair, hat, or neck.` | `Seamlessly fill the entire forehead, eye area, mouth area, and cheeks with smooth matching anime skin tone and edge shading. End cleanly along the chin/jawline.` |
| **首（独立・襟より奥）** | `Isolate ONLY the character's neck, throat, and upper collarbone/trapezius skin base, completely separated from the head.` | `Extend the top of the neck upward behind where the chin sits (for head Y/Z tilt) and extend the collarbone/shoulders downward behind the collar/clothing so no gaps ever appear.` |
| **右耳（向かって左・新規補完）** | `Generate ONLY a matching anime-style human ear on the VIEWER'S LEFT side of the head (at natural eye-to-nose height, tucked cleanly at the side of the jawline), matching the exact skin tone, inner-ear peach shading, and lineart weight of the reference image.` | `Even if hidden by hair in the original illustration, generate the complete ear at the exact anatomical position for Live2D X-axis head rotation.` |
| **左耳（向かって右・新規補完）** | `Generate ONLY a matching anime-style human ear on the VIEWER'S RIGHT side of the head (symmetrical to the other ear, at natural eye-to-nose height), matching the exact skin tone, inner-ear shading, and lineart.` | `Generate the complete ear at the exact anatomical position for Live2D X-axis head rotation.` |
| **耳飾り（左右別）** | `Isolate ONLY the earring/ear accessory on the VIEWER'S LEFT [or RIGHT] side.` | `Complete the top earring hook/post cleanly for independent swing physics.` |

---

### 【C. 髪の毛・帽子・頭アクセ（多層物理揺れ：16〜22パーツ）】推奨入力：`head_crop` (1:1)

| パーツ名 | PART_TASK | INPAINT_INSTRUCTION |
|---|---|---|
| **帽子 / ヘッドドレス本体** | `Isolate ONLY the main hat / headdress body, WITHOUT detachable ribbons, brooches, or pom-poms (or keep together if non-moving).` | `Cleanly finish the inner rim that rests against the head.` |
| **帽子 / 頭アクセ小物** | `Isolate ONLY the bow / ribbon / brooch / charm / pom-pom attached to the hat/head.` | `Keep clean edges for secondary bounce physics.` |
| **帽子_裏地（Y回転用）** | `Generate ONLY the shadowed inner underside/brim lining of the hat visible when the head tilts upward or rotates.` | `Match the hat's shadow palette smoothly behind the head.` |
| **ヘアピン / 前髪飾り** | `Isolate ONLY the small hairpins / clips on the bangs.` | `Erase all hair beneath them.` |
| **アホ毛 / 飛び毛** | `Isolate ONLY the ahoge / wispy stray hair strands protruding from the crown or bangs.` | `Extend the root slightly inward for smooth root-anchored sway.` |
| **頭頂部・側頭上部（エアインテーク上〜ツインテ付け根つなぎ）** | `Isolate ONLY the top crown, hair-parting dome, and upper-left / upper-right scalp hair sitting ABOVE the bangs / air-intakes and wrapping back toward the twintail / side-tail tie roots (WITHOUT dangling front bangs tips, cheek-framing side locks, hairpins, ribbons, or the twintails themselves).` | `Smoothly complete the continuous rounded top-and-upper-side head hair cap behind the bangs roots, hairpins, and ribbons so downward Y-axis tilt, bangs sway, and twintail movement never expose a seam at the top or upper sides of the head.` |
| **前髪_中央（メイン束）** | `Isolate ONLY the central bangs locks falling over the center of the forehead and between the eyes, WITHOUT hairpins, WITHOUT outer side-bangs, and WITHOUT face-framing side locks.` | `Complete the top hair roots seamlessly where covered by any hat/headband, and inpaint cleanly where hairpins were removed.` |
| **前髪_向かって左 / 右** | `Isolate ONLY the outer-left [or outer-right] bangs locks framing the temple/outer eyebrow, WITHOUT the center bangs and WITHOUT the long cheek-framing side locks.` | `Complete the top roots smoothly behind the hat and center bangs.` |
| **横髪_向かって左 / 右** | `Isolate ONLY the long face-framing side hair locks on the VIEWER'S LEFT [or RIGHT] side curving past the cheek/jawline.` | `Complete the upper root connection smoothly behind the bangs and hat.` |
| **側頭部・もみあげ回り込み髪（左 / 右）** | `Generate ONLY the inner temple / sideburn hair layer on the VIEWER'S LEFT [or RIGHT] side sitting between the ear and the cheek behind the main side lock.` | `This wrap-around layer prevents bald gaps when the head rotates strongly on the X-axis. Match exact hair color, shading, and lineart.` |
| **サイドテール / ツインテ_リボン（左 / 右）** | `Isolate ONLY the ribbon bow / hair tie (and hanging charms) on the VIEWER'S LEFT [or RIGHT] twintail/side-tail.` | `Erase all hair strands completely.` |
| **サイドテール / ツインテ_髪（左 / 右）** | `Isolate ONLY the twintail / pigtail hair on the VIEWER'S LEFT [or RIGHT] side, WITHOUT its ribbon/hair tie.` | `Naturally inpaint the hair strands behind where the ribbon sat and extend the root cleanly behind the side hair.` |
| **後ろ髪_中央（首裏ベース）** | `Isolate ONLY the central back hair mass directly behind the head and neck, WITHOUT front bangs, side locks, or twintails.` | `Smoothly inpaint and fill the entire back-hair volume behind where the face and neck sit so head XYZ rotation never shows gaps.` |
| **後ろ髪_向かって左 / 右（揺れ束）** | `Isolate ONLY the outer-left [or outer-right] back hair volume extending behind the shoulders/neck.` | `Complete inner edges smoothly behind the neck/shoulders for layered back-hair sway.` |

---

### 【D. 上半身・アウター・腕関節・胴体回り込み（16〜20パーツ）】推奨入力：`upper_crop` (1:1) または `full_body`

| パーツ名 | PART_TASK | INPAINT_INSTRUCTION |
|---|---|---|
| **首元リボン / ネクタイ** | `Isolate ONLY the collar ribbon / bow / necktie at the neck.` | `If it has a dangling charm/bell/pom-pom, optionally split the charm into a separate physics layer.` |
| **ケープ / 上着_表（左右別または一体）** | `Isolate ONLY the outer front surface of the cape / jacket / cardigan (VIEWER'S LEFT half or VIEWER'S RIGHT half, or full front).` | `Naturally inpaint any small area occluded by raised hands, hair, or neck ribbons. Do NOT include the dark inner lining.` |
| **ケープ / 上着_裏地（X回転回り込み用）** | `Generate ONLY the shadowed inner lining / back interior of the cape / open jacket visible behind the torso and sleeves when the body rotates on the X-axis.` | `Match the shadowed interior color and smoothly bridge behind the torso/arms.` |
| **腕_手（指）（左 / 右）** | `Isolate ONLY the hand and fingers on the VIEWER'S LEFT [or RIGHT] side, ending cleanly at the wrist.` | `Slightly round/complete the wrist joint so it rotates smoothly inside the cuff.` |
| **腕_袖口ファー / カフス（左 / 右）** | `Isolate ONLY the wrist cuff / fur trim on the VIEWER'S LEFT [or RIGHT] arm.` | `Keep clean overlap edges over the sleeve.` |
| **腕_前腕（肘〜手首）（左 / 右）** | `Isolate ONLY the forearm / lower sleeve segment (from elbow to wrist) of the arm on the VIEWER'S LEFT [or RIGHT] side, WITHOUT the hand or cuff.` | `Slightly round the elbow joint and close the wrist end for clean elbow bending.` |
| **腕_上腕（肩〜肘・アウター奥）（左 / 右）** | `Isolate ONLY the upper arm / upper sleeve segment (from shoulder to elbow) of the arm on the VIEWER'S LEFT [or RIGHT] side.` | `Extend and round the shoulder cap upward/inward behind the cape/collar so raising or rotating the arm never creates gaps.` |
| **胴体_胸部（呼吸・揺れ用）** | `Isolate ONLY the upper chest / bust garment area of the torso.` | `Inpaint areas occluded by cape, collar ribbon, hair, or raised arms.` |
| **胴体_腹部・腰ベース** | `Isolate ONLY the central torso / waist garment from under the chest down to the waist/hip.` | `Inpaint areas occluded by waist ribbons, belts, or arms cleanly.` |
| **胴体_側面回り込み（X回転用）** | `Generate ONLY the subtle shadowed side-torso / underarm / back-edge wrap-around extension behind the chest and waist.` | `Allows large body X-axis rotation without flat cardboard edges.` |
| **羽 / 尻尾 / マント背（左右別）** | `Isolate ONLY the wing on the VIEWER'S LEFT [or RIGHT] side [or tail], keeping the EXACT original angle, curve, and silhouette.` | `Do NOT alter the angle. Extend only the inner root slightly behind the back/shoulders for pivot attachment.` |

---

### 【E. 下半身・腰リボン・スカート・脚関節・靴（16〜20パーツ）】推奨入力：`lower_crop` (1:1) または `full_body`

| パーツ名 | PART_TASK | INPAINT_INSTRUCTION |
|---|---|---|
| **腰リボン_中央結び目・飾り** | `Isolate ONLY the central knot / holly / brooch of the waist bow.` | `Clean outer edge.` |
| **腰リボン_ループ本体** | `Isolate ONLY the left and right bow loops of the waist bow, WITHOUT hanging tails or dangling charms.` | `Complete behind the center knot.` |
| **腰リボン_垂れ紐・チャーム（揺れ用）** | `Isolate ONLY the hanging ribbon tails / star charm / pom-poms below the waist bow.` | `Extend top attachment slightly behind the knot for independent swing physics.` |
| **スカート_装飾（サイドリボン・チェーン等）** | `Isolate ONLY the decorative side bows, charms, and hanging chains on the skirt.` | `Keep crisp details for independent secondary physics.` |
| **スカート_前フリル（上段 / 下段）** | `Isolate ONLY the upper [or lower] ruffled tier of the front skirt.` | `Inpaint the top edge cleanly behind the waist ribbon or upper tier so each tier can sway with phase lag.` |
| **スカート_背面垂れリボン（左 / 右）** | `Isolate ONLY the long hanging ribbon tail behind the skirt hem on the VIEWER'S LEFT [or RIGHT] side.` | `Extend top root slightly upward behind the skirt hem.` |
| **スカート_裏地（内側・奥フリル）** | `Generate ONLY the shadowed inner back fabric of the skirt visible behind the upper leg segments when the skirt sways or body rotates.` | `Match the shadowed inner hem curve and extend smoothly behind the legs.` |
| **脚_上部（太もも・左右別）** | `Isolate ONLY the upper leg segment (and any decorative leg strap/band accessory) on the VIEWER'S LEFT [or RIGHT] side.` | `Add a small top overlap margin for 2D rigging and round the knee joint smoothly.` |
| **脚_下部（すね・ふくらはぎ・左右別）** | `Isolate ONLY the lower leg segment (from knee to ankle, including socks/legwear) on the VIEWER'S LEFT [or RIGHT] side.` | `Round the knee overlap slightly and extend the ankle downward into the shoe/boot cuff.` |
| **靴 / ブーツ（左右別・飾り分離可）** | `Isolate ONLY the shoe / boot on the VIEWER'S LEFT [or RIGHT] side (optionally splitting bow/fur cuff onto a separate layer).` | `Keep exact sole perspective and clean top cuff edge.` |

> **安全フィルタ誤判定を防ぐコツ**：脚やスカート裏地のプロンプトで `bare` / `garter` / `harness` / `suspender` / `underside cavity` などの語を使うと画像生成の安全フィルタに誤反応しやすくなります。上記のように `upper leg segment` / `decorative leg strap` / `inner back fabric` といった中立な2Dゲーム素材用語を使うか、拡大クロップではなく `full_body`（全身画像）を参照に渡すと通りやすくなります。

---

### 【F. 乗算影（Multiply）＆加算ハイライト（Add）レイヤー（8パーツ）】

テンプレートB（`#FFFFFF` 純白背景）または テンプレートC（`#000000` 純黒背景）を使用：

1. **`影_前髪落ち影` `[Multiply]`** (`face_zoom`)
   - `Generate ONLY the soft cast shadow that the front bangs and side hair cast onto the forehead, upper cheeks, and temples.`
2. **`影_首影` `[Multiply]`** (`face_zoom`)
   - `Generate ONLY the soft chin/jawline cast shadow falling onto the upper neck.`
3. **`影_ケープ・襟落ち影` `[Multiply]`** (`upper_crop`)
   - `Generate ONLY the soft cast shadow that the collar, cape, or outer jacket casts onto the torso and sleeves underneath.`
4. **`影_腕落ち影` `[Multiply]`** (`upper_crop`)
   - `Generate ONLY the soft cast shadow that raised arms or sleeves cast onto the chest/torso behind them.`
5. **`影_腰リボン・ベルト落ち影` `[Multiply]`** (`upper_crop`)
   - `Generate ONLY the soft cast shadow that the waist ribbon, belt, and hanging charms cast onto the torso and upper skirt behind them.`
6. **`影_スカート落ち影` `[Multiply]`** (`lower_crop`)
   - `Generate ONLY the soft cast shadow that the skirt hem casts onto the upper thighs.`
7. **`影_後ろ髪・羽落ち影` `[Multiply]`** (`full_body`)
   - `Generate ONLY the subtle ambient shadow between the body/head and the back hair/wings.`
8. **`光_髪天使の輪ハイライト` `[Add/Screen]`** (`head_crop`, テンプレートC)
   - `Generate ONLY the glossy bright anime hair highlight band (angel ring) across the bangs and side hair so it can shift dynamically with head lighting.`

---

## 4. Google AI Studio で手動実行する際のチェックリスト

1. **モデル選択**: Nano Banana 3 / Gemini Image Editing 対応モデル
2. **Temperature**: `0.25` 前後（高くすると位置がズレたり別デザインになる）
3. **添付画像**: 必ず `#00FF00`（緑系キャラは `#FF00FF`）のベタ塗り背景画像（全身 or 1:1拡大クロップ）を添付
4. **プロンプト構成**: `テンプレートA（or B / C）` の `{PART_TASK}` と `{INPAINT_INSTRUCTION}` に辞書の文章をコピペして実行
5. **後処理**: 本リポジトリの [start_gui.bat](start_gui.bat)（GUIツール）や [generate_with_api.py](generate_with_api.py) を使うと、グリーンバックのデスピル透過・1:1クロップの元座標復元・乗算/加算レイヤー付きPSD書き出しまで自動化できます。

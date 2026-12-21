# Live2D Parts Separation & PSD Studio

[日本語](README.md) | **English**

A local Web GUI tool and prompt guide powered by the Gemini API (`gemini-4-neon` + `gemini-nano-banana-3`, etc.) to separate character illustrations into high-articulation Live2D parts and export them as a **layered `.psd` file with Japanese/UTF-8 layer names and blend modes (Normal / Multiply / Add / Screen)**.

![Live2D Parts Separation & PSD Studio Screenshot](docs/screenshot.png)

## Create hidden temple hair from side profiles

1. Prepare a front-facing illustration and a registered face-base layer. Open **＋ 側面画から横髪を作成** in the layer panel.
2. Generate both side profiles using the selected Gemini image model (requires an API key and may incur charges), or load an existing two-profile sheet locally. PNG, JPEG and WebP files up to 4096 px on the long edge are supported.
3. Check that the noses point toward the middle of the sheet and the accessories match the corresponding sides of the original illustration. Save the profile sheet if desired.
4. Trace the left and right temple hair separately with at least three points. Follow the strands from the outer eye hairline back over the ear, excluding skin, ears, bangs and accessories. Inspect the cutout previews.
5. Select the face base and set the strand width (10–35% of the face width, preserving the aspect ratio). Click **左右を非表示で追加** to add two hidden layers just in front of the face. Repeating the operation adds another pair.
6. Toggle each new layer on and adjust its position and scale. Hide the layers again before PSD export. Configure their movement and visibility in the Live2D modeling software.

The alternative mode **正面の横髪から簡易作成** creates backing locks by sampling the existing front-view side-hair layers without an API call.

## Key Features

- **Project Management (New / Save / Load / ZIP)**
  - Save and switch between full projects (source illustration, generated part PNGs, layer order, blend modes, transforms, prompts, and crop boxes) in the local `projects/` directory (`Ctrl+S` quick-save supported)
  - Project manager modal with source thumbnails, resolution, generation progress, and last-updated timestamps, plus portable `.l2dproj.zip` export/import with reference images
- **A-Pose Conversion**
  - Converts posed character illustrations into a clean front-facing Live2D rigging A-pose while preserving art style, expression, and outfit details (includes automatic backup & restore of the original pose, plus prompt copy)
- **AI Auto-Planning (`gemini-4-neon`), Universal 59-Layer Preset & Plan JSON Import**
  - Automatically designs a 40–70 layer high-articulation Live2D plan (front/back splits, fine eye/mouth/hair separation including eyelid creases, lower lashes, split pupil/iris, upper/lower lips & teeth, tongue, top crown/parting hair, Add-blend hair highlights, ahoge, split L/R articulated arms, legs, boots, chest/waist, Multiply cast shadows, and X-rotation wrap-around parts)
  - Also includes a one-click 59-layer universal high-articulation preset, manual layer creation and deletion, [drag-and-drop layer reordering](#reorder-layers), and a bangs-removed reference back-hair generator to prevent front bangs bleed
  - Supports API-free **[Copy Planner Prompt & Import Plan JSON](#import-plan-json-from-external-ai--agents-no-api-required)** so external AI chats or coding agents can generate the layer plan directly
- **High-Res Smart Generation (`gemini-nano-banana-3`)**
  - Set the **API generation size** (Auto / 1K / 2K / 4K / 8K) independently from the **PSD output size** (Original / 2K / 4K / 8K). Each layer can override the API size. Auto goes up to 4K
  - Normal layers generated with Nano Banana 3 use transparent PNGs. Turn off **Transparent PNG** (透過PNG) to switch to chroma key
  - Supports [parallel batch generation of missing parts](#batch-generate-missing-parts), individual regeneration, and image clearing
  - Stops generation and displays the reason when Gemini reports a safety block
- **Auto-Fit 1:1 Zoom Crops & Manual Adjustment**
  - Automatically calculates 4 square crop regions (`face_zoom`, `head_crop`, `upper_crop`, `lower_crop`) from the character's alpha bounding box
  - Supports square crop sizes larger than image width (up to 250%) with automatic chroma-key side padding, guaranteeing generous upper/lower body overlap and zero feet/waist cutoff even on tall standing illustrations with exact 1:1 pixel alignment
  - Fine-tune X / Y / Size (%) directly in the **1:1 Zoom Crops** tab, with one-click **Align to Bottom** (`lower_crop`) and **Auto-Fit from Character** buttons
  - Use [per-part crops](#generate-small-parts-with-local-crops) to generate small details such as eyebrows and hairpins from a closer view with padding
- **Recursive Sub-Part Splitting**
  - Split any already-generated part into 2–5 finer sub-parts via AI suggestion or custom names (the original parent layer is hidden and preserved non-destructively)
  - [Split and auto-generate](#split-and-generate-sub-parts-in-parallel) generates the newly created sub-parts in parallel
- **[Live2D Modeling References](#generate-head-and-expression-references)**
  - Generate eight head directions and twelve face expressions, with an orbit GIF preview and download for head angles
  - Export PNG sheets and ZIPs of individual images. References that match the current settings are included as hidden layers at the top of the PSD
- **Manual Workflow Support**
  - Copy ready-to-use prompts for Google AI Studio and drag-and-drop manually generated PNGs into any layer (with automatic chroma-key / white-bg shadow / black-bg highlight transparency conversion)
- **Fast Preview & PSD Export**
  - Preview tabs for the original, composite, selected layer, crops, and references, plus a 50%–300% zoom slider
  - Per-layer opacity, X/Y offset, and scale adjustments (applied to both preview and PSD), with one-click `.psd` export compatible with Photoshop, CLIP STUDIO PAINT, and Live2D Cubism

## Quick Start (Windows)

### Requirements
- Python 3.10+ (`pillow`, `numpy`, `opencv-python`, `requests`)
  - The GUI server (`gui_server.py`) calls the Gemini REST API directly via `requests`, so installing the `google-genai` SDK is not required for GUI usage.

### Launch
1. Double-click `start_gui.bat` (or run `python gui_server.py`)
2. Your browser opens automatically at `http://127.0.0.1:8765` (customizable via the `PORT` environment variable)
3. Enter your Gemini API key in the top bar. The page keeps the key until it closes or reloads. Leave the field blank to use the `GEMINI_API_KEY` environment variable instead.

Project ZIPs contain the source illustration, part images, head and expression reference PNGs, and layer settings. The app validates the archive and its images before replacing the current project. The ZIP limit is 512 MiB compressed and 1 GiB uncompressed.

### Batch generate missing parts

1. Load the source illustration and set up the layers with AI planning, the preset, or manual layer creation.
2. Set **Concurrent requests** (同時送信数) to a value from 1 to 70. The default is 50.
3. Click **Generate missing parts** (未生成を一括生成). Layers with an image are skipped.

The batch limit is 50 requests per minute. A concurrency setting of 51 or higher raises the per-minute limit to that value.

When generating a batch with Nano Banana 3, the app uploads shared references to the Gemini Files API once and reuses them within the batch. It attempts to delete the temporary files when the batch ends. If a file reference is unavailable, the app attaches the image directly.

Clicking **Stop** (停止), receiving a Gemini safety block, or hitting a rate limit stops new requests. The app waits for requests already sent and saves any images they finish. To resume afterward, click **Generate missing parts** again.

### Reorder layers

Drag the **⠿** handle at the left of a layer row and drop it where the purple line appears. Layers higher in the list appear in front. The app saves the new order and applies it to the composite preview and PSD export. You can also use **▲ / ▼** to move a layer one row at a time.

### Generate small parts with local crops

1. Select a normal layer and open **Per-Part Crop** (パーツ別クロップ). If AI planning found a small part's bounds, a box appears on the original image. Drag around the part to set or adjust its bounds manually.
2. Under **Generation reference** (生成時の参照), choose **Per-Part Crop** (パーツ別クロップ) for distinctive details such as hairpins. Choose **Per-Part Crop + Full Reference** (パーツ別クロップ＋全体参照) when context helps, such as for an eyebrow partially covered by bangs. Choose **Use Input Crop Setting** (入力クロップ設定を使用) to go back to the broader crop.
3. Generate with Nano Banana 3 and **Transparent PNG** enabled. With **Smart Res** (節約) and **Auto** API size, the app selects the generation size from the padded crop's dimensions on the PSD canvas. It places the result back at the original position.

The **Per-Part Crop** checkbox (パーツ別クロップ) is on by default. Turn it off to use the existing input crops for both individual and batch generation. Turn it back on to use each layer's saved bounds and reference settings.

### Split and generate sub-parts in parallel

1. Select a layer with a generated image. Enter comma-separated sub-part names or leave the field blank to let AI suggest how to split it.
2. Click **Split and auto-generate** (分割して自動生成) to generate just the new sub-parts in parallel. This uses the same **Concurrent requests** setting as batch generation, with a default of 50 and a range of 1 to 70.

Click **Stop** (停止) to stop new requests and let requests already sent finish. To create the layers without generating images, click **Create layers only** (レイヤーだけ作成).

### Generate head and expression references

1. Open **8-Direction Head Reference** (8方向参照 (頭部)) and set the X and Y angles and the framing relative to the head crop. Batch generation sends the four cardinal views in parallel first, followed by the four diagonals. Each diagonal uses the front image and its matching horizontal and vertical views when they are available. You can also regenerate individual directions.
2. Open **Face Expression Reference** (表情参照 (顔アップ)) to generate five vowel shapes, closed mouth, closed eyes, joy, sadness, anger, surprise, and a half-lidded expression. Batch generation sends up to four missing expressions at a time.
3. Download a PNG sheet or a ZIP with the individual PNGs from either tab. Use **Orbit GIF Preview** (回転GIFプレビュー) on the head tab to toggle guides and save the GIF.

Changing the angles or framing excludes mismatched images from the grid and from PSD, sheet, and GIF output. Returning to the earlier settings shows the previous images again until they are regenerated. Project ZIPs carry the reference images with the project.

### Import plan JSON from external AI / agents (No API required)

Instead of calling the Gemini API for planning, you can let an external AI agent or web chat AI design the layer plan JSON and import it directly into the studio.
Applying a plan replaces the layer configuration in the active project.

#### Option 1: Instructing a local AI coding agent (Claude Code / Codex / Gemini CLI, etc.)
With the repository open, give the agent a prompt like:

```text
Inspect gui_project/source.png and create a high-articulation Live2D parts separation plan JSON following PLANNER_PROMPT in gui_server.py (layers_front_to_back, recommended_crops, chroma_key_hex).

Save the JSON as plan.json (or if the local server is running at http://127.0.0.1:8765, POST it directly to /api/import_plan_json as {"plan": ...}).
```

- Once `plan.json` is saved, click **Import Plan JSON** (設計JSON読込) → **Select .json file** → **Apply** in the left panel.
- If the local server is running, the agent can also `POST http://127.0.0.1:8765/api/import_plan_json` directly to apply the plan automatically.

#### Option 2: Using a web chat AI (Gemini / Claude / ChatGPT in browser)
1. Click **Copy Planner Prompt** (設計プロンプトコピー) in the left panel to copy the latest `PLANNER_PROMPT`.
2. Attach your character illustration in the web chat, paste the prompt, and generate the JSON.
3. Copy the output JSON, open **Import Plan JSON** (設計JSON読込), paste it (markdown ` ```json ... ``` ` code fences are stripped automatically), and click **Apply** — crops are validated, bottom-clamped, and rebuilt automatically.

### Preview an exported PSD in the browser

Drop a layered PSD into the [LivLiv Player browser importer](https://livliv-dev.github.io/player/example/import.html) to preview it without Cubism. A 2K PSD of about 30 MiB loaded successfully and responded to the nod and Test Talk controls. The importer reduced this example from 111 to 80 layers. Check **Import Report** for the resulting layer count.

Large exports can reach the importer's limits. The tested 8K PSD (about 482 MiB) exceeded the file-size limit, and the tested project ZIP (about 940 MiB) exceeded the expanded-size limit. Start with a 2K PSD for browser previews.

## File Structure
- `gui_server.py` — Local HTTP server, Gemini REST API integration, project management, and crop engine
- `psd_exporter.py` — Despill chroma-key (Green/Magenta), Multiply shadow / Add highlight conversion, and Photoshop / Live2D compatible PSD writer
- `gui/index.html` — Web GUI frontend
- `start_gui.bat` — Windows one-click launcher
- `install_sdk.bat` — Helper batch script to install Python dependencies
- `generate_with_api.py` — CLI batch generation script (`google-genai` SDK version)
- `live2d_prompts.md` — Comprehensive Live2D parts separation prompt guide

## License

The source code is available under the [MIT License](LICENSE). The license excludes the character illustration shown in the screenshot.

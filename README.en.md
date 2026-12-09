# Live2D Parts Separation & PSD Studio

[日本語](README.md) | **English**

A local Web GUI tool and prompt guide powered by the Gemini API (`gemini-4-neon` + `gemini-nano-banana-3`, etc.) to separate character illustrations into high-articulation Live2D parts and export them as a **layered `.psd` file with Japanese/UTF-8 layer names and blend modes (Normal / Multiply / Add / Screen)**.

![Live2D Parts Separation & PSD Studio Screenshot](docs/screenshot.jpg)

## Key Features

- **Project Management (New / Save / Load / ZIP)**
  - Save and switch between full projects (source illustration, generated part PNGs, layer order, blend modes, transforms, prompts, and crop boxes) in the local `projects/` directory (`Ctrl+S` quick-save supported)
  - Project manager modal with source thumbnails, resolution, generation progress, and last-updated timestamps, plus portable `.l2dproj.zip` export/import
- **A-Pose Conversion**
  - Converts posed character illustrations into a clean front-facing Live2D rigging A-pose while preserving art style, expression, and outfit details (includes automatic backup & restore of the original pose, plus prompt copy)
- **AI Auto-Planning (`gemini-4-neon`) & Universal 43-Layer Preset**
  - Automatically designs a 40–70 layer high-articulation Live2D plan (front/back splits, fine eye/mouth/hair separation, Multiply cast shadows, and X-rotation wrap-around parts such as ears and inner linings)
  - Also includes a one-click 43-layer universal preset and manual layer add / reorder / delete
- **High-Res Smart Generation (`gemini-nano-banana-3`) & Safety-Filter Auto-Fallback**
  - Supports `Original / 2K / 4K / 8K` output resolutions; Smart Resolution mode automatically generates small parts and soft shadows at `1K` to save API cost and time (toggleable)
  - Supports batch generation of ungenerated parts (with stop control), single-part regeneration, and image clearing
  - Automatically retries with neutral 2D game-art rigging wording—and falls back to `full_body` context if needed—when a zoomed leg/outfit crop triggers a false-positive safety block
- **Auto-Fit 1:1 Zoom Crops & Manual Adjustment**
  - Automatically calculates 4 square crop regions (`face_zoom`, `head_crop`, `upper_crop`, `lower_crop`) from the character's alpha bounding box
  - Supports square crop sizes larger than image width (up to 250%) with automatic chroma-key side padding, guaranteeing generous upper/lower body overlap and zero feet/waist cutoff even on tall standing illustrations with exact 1:1 pixel alignment
  - Fine-tune X / Y / Size (%) directly in the **1:1 Zoom Crops** tab, with one-click **Align to Bottom** (`lower_crop`) and **Auto-Fit from Character** buttons
- **Recursive Sub-Part Splitting**
  - Split any already-generated part into 2–5 finer sub-parts via AI suggestion or custom names (the original parent layer is hidden and preserved non-destructively)
- **Manual Workflow Support**
  - Copy ready-to-use prompts for Google AI Studio and drag-and-drop manually generated PNGs into any layer (with automatic chroma-key / white-bg shadow / black-bg highlight transparency conversion)
- **Fast Preview & PSD Export**
  - Four preview tabs (Original vs. Composite, Composite Only, Selected Layer with auto-zoom toggle, and 1:1 Zoom Crops) plus a 50%–300% zoom slider
  - Per-layer opacity, X/Y offset, and scale adjustments (applied to both preview and PSD), with one-click `.psd` export compatible with Photoshop, CLIP STUDIO PAINT, and Live2D Cubism

## Quick Start (Windows)

### Requirements
- Python 3.10+ (`pillow`, `numpy`, `opencv-python`, `requests`)
  - The GUI server (`gui_server.py`) calls the Gemini REST API directly via `requests`, so installing the `google-genai` SDK is not required for GUI usage.

### Launch
1. Double-click `start_gui.bat` (or run `python gui_server.py`)
2. Your browser opens automatically at `http://127.0.0.1:8765` (customizable via the `PORT` environment variable)
3. Enter your Gemini API key from Google AI Studio in the top header bar (stored only in browser `localStorage` and never committed to Git; the `GEMINI_API_KEY` environment variable is also supported)

## File Structure
- `gui_server.py` — Local HTTP server, Gemini REST API integration, project management, and crop engine
- `psd_exporter.py` — Despill chroma-key (Green/Magenta), Multiply shadow / Add highlight conversion, and Photoshop / Live2D compatible PSD writer
- `gui/index.html` — Web GUI frontend
- `start_gui.bat` — Windows one-click launcher
- `install_sdk.bat` — Helper batch script to install Python dependencies
- `generate_with_api.py` — CLI batch generation script (`google-genai` SDK version)
- `live2d_prompts.md` — Comprehensive Live2D parts separation prompt guide

"""
Live2D パーツ分け & PSD書き出し GUI サーバー
起動: python gui_server.py (または start_gui.bat)
URL:  http://127.0.0.1:8765
"""

import base64
import json
import math
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import webbrowser
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote
from uuid import uuid4

import numpy as np
import requests
from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo

from psd_exporter import (
    PsdSizeError,
    chroma_key_to_rgba,
    white_bg_shadow_to_rgba,
    black_bg_highlight_to_rgba,
    composite_layers_rgba,
    write_psd,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GUI_DIR = os.path.join(BASE_DIR, "gui")
PROJ_DIR = os.path.join(BASE_DIR, "gui_project")
PROJECTS_DIR = os.path.join(BASE_DIR, "projects")
PARTS_OUT_DIR = os.path.join(PROJ_DIR, "parts")
THUMBS_OUT_DIR = os.path.join(PROJ_DIR, "thumbs")
RAW_OUT_DIR = os.path.join(PROJ_DIR, "raw")
STATE_PATH = os.path.join(PROJ_DIR, "project.json")

os.makedirs(PARTS_OUT_DIR, exist_ok=True)
os.makedirs(THUMBS_OUT_DIR, exist_ok=True)
os.makedirs(RAW_OUT_DIR, exist_ok=True)
os.makedirs(PROJECTS_DIR, exist_ok=True)

PLANNER_PROMPT = """You are a senior Live2D Cubism rigger and art-separation director.
Analyze the attached character illustration and design a COMPLETE, high-articulation (高稼働) Live2D parts separation plan (40-70 layers) supporting large XYZ head/body rotation, full facial expressions, layered hair physics, articulated limbs, separate Multiply cast shadows, and 3D wrap-around parts not visible in the neutral front pose.

Output strictly valid JSON with this schema:
{
  "chroma_key_hex": "#00FF00 or #FF00FF (choose whichever has ZERO overlap with the character's palette)",
  "recommended_crops": {
    "face_zoom": [x_norm, y_norm, size_norm],
    "head_crop": [x_norm, y_norm, size_norm],
    "upper_crop": [x_norm, y_norm, size_norm],
    "lower_crop": [x_norm, y_norm, size_norm]
  },
  "layers_front_to_back": [
    {
      "id": "001_part_id",
      "name_jp": "日本語レイヤー名",
      "crop_source": "face_zoom|head_crop|upper_crop|lower_crop|full_body",
      "blend_mode": "normal|multiply|add|screen",
      "part_bbox": null,
      "part_crop_mode": "off",
      "part_task": "Exact English instruction using VIEWER'S LEFT / VIEWER'S RIGHT describing ONLY what to isolate or newly generate",
      "inpaint_instruction": "Exact English instruction for completing occluded areas or wrap-around geometry"
    }
  ]
}

CRITICAL RIGGING RULES:
1. Split any limb/clothing crossing in front AND behind another garment (e.g., hand/forearm in front of cape/coat vs upper arm behind cape/coat). Split arms into upper arm vs forearm/hand with rounded elbow overlaps, and split LEFT and RIGHT legs and shoes onto separate layers.
2. Always separate face skin base from neck (neck sits behind collar and extends far upward behind chin and downward behind collar/collarbones). Inpaint hidden underarm/armpit and torso side areas so raising arms or twisting the body never reveals gaps.
3. Split eyes into VIEWER'S LEFT / RIGHT x (eyebrow, eyelid crease, upper eyelash, lower eyelash/under-eye, glossy eye highlights [add], pupil core, iris base, sclera). CRITICAL FOR EYE RIGGING: (a) Every iris/iris-base layer MUST be reconstructed as a COMPLETE, UNBROKEN FULL OVAL/ELLIPSE — explicitly instruct to paint the full rounded top arc of the iris that is hidden behind the upper eyelashes so the top is NEVER cut off or flattened; (b) Every sclera layer MUST be expanded generously larger than the visible eye opening (extending well above the upper eyelash line, slightly below the lower lash line, and slightly wider at both corners) so Live2D eye-tracking clipping never exposes empty gaps.
4. Split mouth into (upper lip line, lower lip line, upper teeth, lower teeth if visible, tongue, inner mouth cavity) for full A/I/U/E/O vowel articulation.
5. Separate nose (with subtle nose shadow) and cheek blush (multiply) for X-axis parallax.
6. Split hair finely (center/left/right bangs, top crown & upper-side scalp hair above the bangs/air-intakes connecting toward twintails/side-tails, left/right side locks, temple/sideburn wrap-around hair, standalone ahoge/stray hair if present, Add-blend glossy hair highlight ring, accessories separate from hair, multi-layer back hair).
7. Include unseen X-rotation wrap-around parts: left/right ears (even if hidden), inner cape/coat/skirt lining, torso side wrap-around, wing/tail roots.
8. Include separate Multiply cast-shadow layers (bangs on face, chin on neck, cape/collar on torso, waist ribbon on skirt, skirt hem on thighs).
9. CROP BOXES (`recommended_crops`): Each crop is a square of pixel side `size = size_norm * min(width, height)` anchored at `(x_norm * width, y_norm * height)`. `size_norm` may be up to 1.3 on tall standing images (chroma-key padding is added automatically). CRITICAL: `lower_crop` MUST reach all the way down to the very bottom of the shoes/feet (`y_norm + size / height >= 1.0`) so legs and boots are NEVER cut off!
   For a small, clearly located NORMAL layer, return the tight `part_bbox` as [ymin, xmin, ymax, xmax], normalized to 0–1000 against this entire input image. Keep its original `crop_source` as a fallback. Set `part_crop_mode` to "local" for self-contained details such as distinctive hairpins, or "context" when full-character context helps identify the correct part, such as an eyebrow partly covered by bangs. Use null and "off" if placement is uncertain, substantial reconstruction is needed, or the part is large or spread out. Do not add padding to `part_bbox`.
10. NEUTRAL 2D GAME-ART TERMINOLOGY: Always describe every part using neutral, all-ages 2D game-art / Live2D sprite terminology. For legs and skirt layers, use neutral terms like "upper leg segment", "lower leg segment", "decorative black leg strap/band", "inner skirt back fabric".
11. BACK HAIR SEPARATION: For any back-hair / rear-head base layer (`hair_back`), ALWAYS explicitly instruct to COMPLETELY ERASE all front bangs, forehead hair strands, cheek-framing side locks, and hairpins/ribbons (since those are on separate front layers), leaving ONLY the smooth, solid, softly shaded rear-of-head dome and nape hair behind the face and neck with NO dangling front bang tips.
"""

TEMPLATE_NORMAL = """Edit the reference character illustration for professional high-articulation Live2D rigging parts separation.
Target Part: {task}

STRICT RULES:
1. EXACT PIXEL POSITION LOCK (DO NOT CENTER): Keep the EXACT same framing, canvas position, pixel coordinates, scale, proportions, perspective, art style, lineart weight, colors, and shading as the reference image. NEVER recenter, enlarge, shrink, crop, shift, or tilt the isolated part into the middle of the canvas — even if the part is small and off-center, it MUST remain at its exact original off-center pixel location with asymmetric empty {bg_hex} space around it.
2. CLEAN CHROMA KEY: Completely erase ALL other parts of the character and replace every erased area with the exact same flat solid pure {bg_hex} background as the reference image.
3. NO BACKGROUND ARTIFACTS: No drop shadows, no ambient occlusion bleeding onto the {bg_hex} background, no gradients, no vignette, no extra objects.
4. OCCLUSION & WRAP-AROUND: {inpaint}
"""

TEMPLATE_TRANSPARENT = """Isolate a Live2D rigging layer from the supplied character illustration.
Target part: {task}
Keep its original canvas framing, coordinates, scale, silhouette, line art, colors and shading.
Return only the named part on a full-canvas transparent PNG. Preserve fine edges and intended partial transparency.
Remove all other parts. Keep the part in its original position without centering or cropping it.
Fill only the hidden regions needed for motion: {inpaint}
"""

BACK_HAIR_PRESET_ID = "057_hair_back"
TEMPLATE_REAR_HAIR = """Paint the hidden rear hair base for a front-view Live2D head.
Use the reference for head position, scale, and hair colors. The requested layer is the compact hair shape behind the face and ears.

Shape: {task}
Hidden interior: {inpaint}
Use softly shaded hair with uninterrupted strands inside the shape. Keep the front-facing fringe, foreground hair strands, ponytails, and accessories completely outside this layer.
Return the full original canvas with {background} everywhere outside the rear-hair shape.
"""

TEMPLATE_MULTIPLY = """Edit the reference character illustration to generate a standalone Multiply-blend cast shadow layer for Live2D rigging.
Shadow Target: {task}

STRICT RULES:
1. EXACT POSITION LOCK: Keep the EXACT same framing, canvas position, and scale as the reference image. Do NOT move or resize anything.
2. PURE WHITE BACKGROUND: Output ONLY the soft anime-style cast shadow painted in subtle cool shadow tones matching the illustration's shadow palette on a 100% pure flat solid white (#FFFFFF) background.
3. SHADOW ONLY: Completely remove all lineart, base colors, skin/cloth textures, highlights, and the chroma-key background so this image can be used directly as a Multiply (乗算) layer.
"""

TEMPLATE_ADD = """Edit the reference character illustration to generate a standalone Add/Screen-blend highlight layer for Live2D rigging.
Highlight Target: {task}

STRICT RULES:
1. EXACT POSITION LOCK: Keep the EXACT same framing, canvas position, and scale as the reference image.
2. PURE BLACK BACKGROUND: Output ONLY the bright specular highlights / catchlights / glossy hair ring on a 100% pure flat solid black (#000000) background.
3. HIGHLIGHT ONLY: Completely remove all lineart, base colors, shadows, and chroma-key background.
"""

TEMPLATE_APOSE = """Redraw the character from the reference illustration in a clean, neutral front-facing Live2D rigging A-pose (standing reference sheet pose) on a flat solid pure {bg_hex} chroma-key background.

STRICT PRESERVATION RULES:
1. EXACT ART STYLE & IDENTITY: Preserve the EXACT anime art style, lineart weight, brush texture, color palette, shading, and rendering quality of the reference image.
2. EXACT FACE & EXPRESSION: Keep the character's EXACT face, eye shape/color, eyelashes, eyebrows, blush, and facial expression unchanged.
3. EXACT DESIGN & DETAILS: Keep the EXACT hairstyle, hair split/gradient colors, hat, ribbons, ornaments, embroidery, patterns, buttons, lace, ruffles, tights pattern, shoes/boots, and wings/accessories with 100% fidelity. Do NOT redesign or simplify any outfit details.
4. CLEAN LIVE2D A-POSE:
   - Stand facing directly forward (front view, symmetrical upright posture).
   - Lower BOTH arms naturally and angle them gently outward at about 25-35 degrees away from the torso/skirt in a relaxed A-pose, with relaxed open palms/fingers, so that NEITHER arm nor hand overlaps the collar, cape, torso, waist ribbon, or skirt.
   - Stand both legs naturally straight and slightly apart (not crossed, not twisted), feet planted cleanly facing forward.
   - Full body centered from head to toe with comfortable margin inside the canvas (do not crop the hat, wings, hands, or shoes).
5. CLEAN CHROMA KEY: Place the character on a 100% flat solid pure {bg_hex} background with NO shadows, NO floor, NO gradients, and NO extra objects.
"""

REF8_DIRECTIONS = [
    ("ul", "左上", -1,  1, "turned {ax} degrees toward the VIEWER'S LEFT and tilted {ay} degrees UPWARD (looking up-left, slightly showing underside of chin)"),
    ("u",  "上",    0,  1, "facing straight forward horizontally (0 degrees yaw) and tilted {ay} degrees UPWARD (chin raised, looking upward, slightly showing underside of chin)"),
    ("ur", "右上",  1,  1, "turned {ax} degrees toward the VIEWER'S RIGHT and tilted {ay} degrees UPWARD (looking up-right, slightly showing underside of chin)"),
    ("l",  "左",   -1,  0, "turned {ax} degrees toward the VIEWER'S LEFT and level vertically (0 degrees pitch, 3/4 view facing viewer's left)"),
    ("r",  "右",    1,  0, "turned {ax} degrees toward the VIEWER'S RIGHT and level vertically (0 degrees pitch, 3/4 view facing viewer's right)"),
    ("dl", "左下", -1, -1, "turned {ax} degrees toward the VIEWER'S LEFT and tilted {ay} degrees DOWNWARD (looking down-left, showing slightly more top of head/crown)"),
    ("d",  "下",    0, -1, "facing straight forward horizontally (0 degrees yaw) and tilted {ay} degrees DOWNWARD (chin tucked down, looking downward, showing slightly more top of head/crown)"),
    ("dr", "右下",  1, -1, "turned {ax} degrees toward the VIEWER'S RIGHT and tilted {ay} degrees DOWNWARD (looking down-right, showing slightly more top of head/crown)"),
]
REF8_DIR_MAP = {d[0]: d for d in REF8_DIRECTIONS}

REF8_DIAGONAL_PARENTS = {
    "ul": ("l", "u"),
    "ur": ("r", "u"),
    "dl": ("l", "d"),
    "dr": ("r", "d"),
}

def build_ref8_anatomy_cues(sx: int, sy: int, ax: int, ay: int) -> str:
    cues = []
    if sx != 0:
        strength = "DRAMATIC, DEEP" if ax >= 45 else ("STRONG, PRONOUNCED" if ax >= 35 else ("CLEAR, UNMISTAKABLE" if ax >= 25 else "GENTLE"))
        side_to = "VIEWER'S LEFT" if sx < 0 else "VIEWER'S RIGHT"
        side_far = "VIEWER'S LEFT" if sx < 0 else "VIEWER'S RIGHT"
        side_near = "VIEWER'S RIGHT" if sx < 0 else "VIEWER'S LEFT"
        cues.append(
            f"- YAW ({strength} {ax}° three-quarter profile turn toward {side_to}): "
            f"Visibly and boldly rotate the ENTIRE HEAD — INCLUDING ALL HAIR AND ANY HEAD ACCESSORIES PRESENT — {ax}° toward the {side_to}:\n"
            f"  * Face: the nose shifts far toward the {side_far} face edge, the {side_far} eye and cheek narrow strongly near the outer contour, "
            f"the {side_near} cheek becomes broad, the {side_near} ear becomes clearly exposed, and the {side_far} ear disappears behind the head.\n"
            f"  * Hair & Headwear 3D Parallax (CRITICAL — DO NOT LEAVE OUTER HAIR FROZEN!): "
            f"shift the hair parting, front bangs, crown volume, and any existing hair accessories/headwear decisively toward the {side_to} with the head; "
            f"rotate all {side_near} hair mass (side hair, back hair, or any side hair bundles/roots if present) CLEARLY FORWARD AND INWARD TOWARD THE CENTER OF THE FRAME "
            f"(shifting toward the {side_to} direction so the outer {side_near} hair silhouette pulls noticeably inward away from the frame edge and shows its side-profile volume closer to the camera — do NOT leave it pinned to the outer edge); "
            f"rotate all {side_far} hair mass BACKWARD so it recedes partially behind the cranium and appears narrower in 3D perspective."
        )
    if sy > 0:
        strength = "DRAMATIC, PRONOUNCED" if ay >= 30 else ("STRONG" if ay >= 20 else "CLEAR")
        cues.append(
            f"- PITCH UP ({strength} {ay}° upward tilt): "
            f"Boldly tilt the chin UPWARD so the character looks clearly up; prominently reveal the underside of the chin and jawline above the neck, "
            f"shift the eyes, eyebrows, nose, and mouth substantially HIGHER on the face, compress the visible forehead/crown height, "
            f"and tilt the top of the head, hair parting, and any headwear/upper hair roots clearly BACKWARD in 3D perspective."
        )
    elif sy < 0:
        strength = "DRAMATIC, PRONOUNCED" if ay >= 30 else ("STRONG" if ay >= 20 else "CLEAR")
        cues.append(
            f"- PITCH DOWN ({strength} {ay}° downward tilt): "
            f"Boldly tuck the chin DOWNWARD toward the collarbone/neckline; prominently show MUCH MORE of the top crown of the head, hair parting, "
            f"and any top headwear tilted FORWARD/DOWNWARD into view, shift the eyes, nose, and mouth substantially LOWER toward the chin, "
            f"and raise the rear/side hair roots higher with the downward-tilted cranium."
        )
    return "\n".join(cues)


TEMPLATE_HEAD_8DIR = """Redraw this anime character's HEAD in a NEW 3D ROTATED POSE for a Live2D Cubism modeling angle reference sheet (do NOT copy the front-facing head!).

TARGET HEAD ROTATION (Angle X = {ax_signed:+d}°, Angle Y = {ay_signed:+d}°):
{anatomy_cues}

IMPORTANT RULES:
1. SUBSTANTIAL 3D HEAD ROTATION: You MUST visibly redraw the entire head, face contour, eyes, nose, mouth, ears, all hair, and any existing head accessories at the requested {ax_signed:+d}° / {ay_signed:+d}° 3D angle. A barely-changed front face or frozen outer hair is WRONG.
2. AXIS DISCIPLINE: {axis_lock_rule}
3. FIXED CAMERA & SHOULDERS: Keep the camera fixed at the same framing and keep the shoulders, collarbones, and neckline/collar facing forward — rotate ONLY the head and upper neck around the neck pivot.
4. CHARACTER CONSISTENCY: Preserve the exact same anime art style, eye color, expression, hairstyle, and existing outfit/accessory design (do NOT add or remove any items).
5. CLEAN BACKGROUND: Flat solid pure {bg_hex} background with no text or grid lines.
"""

TEMPLATE_HEAD_8DIR_DIAGONAL = """Synthesize a CLEAR, UNMISTAKABLE diagonal 3D head pose (Angle X = {ax_signed:+d}°, Angle Y = {ay_signed:+d}°) combining the 3 attached reference images:
- Image 1: Neutral front view (X 0°, Y 0°).
- Image 2: Pure horizontal turn (X {ax_signed:+d}°, Y 0°) — match its horizontal 3/4 yaw, nose/eye horizontal shift, cheek/ear foreshortening, and hair 3D parallax.
- Image 3: Pure vertical tilt (X 0°, Y {ay_signed:+d}°) — match its vertical pitch, chin/crown perspective, and vertical eye/mouth placement.

REQUIRED 3D ANATOMY:
{anatomy_cues}

RULES:
1. CLEAR DIAGONAL SYNTHESIS: Combine Image 2's X-axis yaw with Image 3's Y-axis pitch decisively (no sideways head roll). Do NOT output a neutral front face or frozen outer hair!
2. FIXED CAMERA & SHOULDERS: Keep the camera framing, shoulders, collarbones, and neckline/collar facing forward like Image 1 — rotate ONLY the head and upper neck.
3. CHARACTER CONSISTENCY: Preserve the exact same anime art style, expression, hairstyle, and existing outfit/accessories (do NOT add or remove any items).
4. CLEAN BACKGROUND: Flat solid pure {bg_hex} background with no text or grid lines.
"""


def get_ref8_dir():
    d = os.path.join(PROJ_DIR, "ref_8dir")
    os.makedirs(d, exist_ok=True)
    return d


REFERENCE_SETTINGS_TAG = "Live2D reference settings"
REFERENCE_WORKSPACE = uuid4().hex


def change_reference_workspace(st=None):
    global REFERENCE_WORKSPACE
    REFERENCE_WORKSPACE = uuid4().hex
    if st is not None:
        st["reference_source_id"] = REFERENCE_WORKSPACE


def reference_settings(st, family, key):
    settings = [st.get("reference_source_id", ""), st["width"], st["height"], st["chroma_key_hex"]]
    crops = st["recommended_crops"]
    if family == "ref_8dir":
        settings.extend((crops.get("head_crop"), st.get("ref8_crop_scale", 0.72)))
        if key != "center":
            _, _, sx, sy, _ = REF8_DIR_MAP[key]
            settings.extend((sx * st.get("ref8_angle_x", 45), sy * st.get("ref8_angle_y", 30)))
    else:
        settings.extend((crops.get("face_zoom"), st.get("ref_expr_crop_scale", 1.0)))
    return json.dumps(settings, separators=(",", ":"))


def active_reference_path(st, family, key):
    path = Path(PROJ_DIR) / family / f"{key}.png"
    if not st.get("source_exists") or not path.is_file():
        return None
    try:
        with Image.open(path, formats=["PNG"]) as image:
            saved_settings = image.info.get(REFERENCE_SETTINGS_TAG)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    if saved_settings is None:
        saved_settings = st.get("legacy_reference_settings", {}).get(f"{family}/{key}")
    return path if saved_settings == reference_settings(st, family, key) else None


def write_reference_image(image, path, settings):
    metadata = PngInfo()
    metadata.add_text(REFERENCE_SETTINGS_TAG, settings)
    path = Path(path)
    with tempfile.TemporaryDirectory(prefix=".reference-", dir=path.parent) as scratch:
        pending = Path(scratch) / path.name
        image.save(pending, format="PNG", pnginfo=metadata)
        pending.replace(path)


def default_reference_settings(st):
    # Older projects have images without saved generation settings. Capture the project's
    # existing settings before the first edit so those images are still usable at that setup.
    return {
        f"{family}/{key}": reference_settings(st, family, key)
        for family, keys in REFERENCE_KEYS.items()
        for key in keys
        if key != "center" and (Path(PROJ_DIR) / family / f"{key}.png").is_file()
    }


class ReferenceContextChanged(RuntimeError):
    pass


def check_reference_workspace(revision):
    if revision != REFERENCE_WORKSPACE:
        raise ReferenceContextChanged("作業中のプロジェクトまたは元画像が切り替わりました")


def save_generated_reference(image, path, family, key, settings, revision):
    with PROJECT_LOCK:
        check_reference_workspace(revision)
        if reference_settings(load_state(), family, key) != settings:
            raise ReferenceContextChanged("参照設定が変わりました。現在の設定で生成し直してください")
        write_reference_image(image, path, settings)


def compute_ref8_box(st, w: int, h: int, src: Image.Image = None):
    """首下〜肩の頭部アップ1:1領域 (x0, y0, size) をターゲットキャンバス (w, h) 上で算出する"""
    crop_scale = max(0.45, min(1.0, float(st.get("ref8_crop_scale", 0.72))))
    head_crop = (st.get("recommended_crops") or {}).get("head_crop")
    if head_crop:
        hx0, hy0, hsize = compute_crop_box(head_crop, w, h)
        cx = hx0 + hsize / 2.0
        size = max(128, int(round(hsize * crop_scale)))
        x0 = max(0, min(w - size, int(round(cx - size / 2.0)))) if size <= w else int(round((w - size) / 2.0))
        y0 = max(0, min(h - size, hy0)) if size <= h else int(round((h - size) / 2.0))
        return (x0, y0, size)
    if src is not None:
        bx0, by0, bx1, by1 = get_source_alpha_bbox(src)
        sw, sh = src.size
        sx_r, sy_r = w / max(1, sw), h / max(1, sh)
        bx0, by0, bx1, by1 = bx0 * sx_r, by0 * sy_r, bx1 * sx_r, by1 * sy_r
    else:
        bx0, by0, bx1, by1 = 0, 0, w, h
    bh = max(1.0, by1 - by0)
    cx = (bx0 + bx1) / 2.0
    top_y = max(0, int(round(by0 - bh * 0.01)))
    bot_y = min(h, int(round(by0 + bh * (0.36 * crop_scale))))
    size = max(128, bot_y - top_y)
    x0 = max(0, min(w - size, int(round(cx - size / 2.0)))) if size <= w else int(round((w - size) / 2.0))
    y0 = max(0, min(h - size, top_y)) if size <= h else int(round((h - size) / 2.0))
    return (x0, y0, size)


def build_head_decollete_ref(st, *, save_center=True):
    """首下・肩が少し見える程度の頭部アップ1:1参照画像を生成する"""
    src_path = os.path.join(PROJ_DIR, "source.png")
    if not os.path.isfile(src_path):
        raise InvalidProject("先にイラストをアップロードしてください")
    bg_hex = st.get("chroma_key_hex", "#00FF00")
    bg_rgb = hex_to_rgb(bg_hex)
    with Image.open(src_path) as src_im:
        src = src_im.convert("RGBA")
    w, h = src.size
    x0, y0, size = compute_ref8_box(st, w, h, src=src)

    # Build transparent center.png and chroma-key RGB reference
    center_rgba = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    center_rgba.paste(src, (-x0, -y0))
    if save_center:
        ref8_dir = get_ref8_dir()
        write_reference_image(center_rgba, Path(ref8_dir) / "center.png", reference_settings(st, "ref_8dir", "center"))

    bg = Image.new("RGBA", (size, size), (*bg_rgb, 255))
    ref_rgb = Image.alpha_composite(bg, center_rgba).convert("RGB")
    return ref_rgb, bg_hex


def iter_ref8_psd_layers(st, tw: int, th: int, ref8_snapshot_dir: Path, ref8_box):
    """生成済みの8方向頭部参照画像をPSD最上位の非表示レイヤーとして生成する"""
    if not ref8_snapshot_dir.is_dir():
        return
    ax = int(st.get("ref8_angle_x", 45))
    ay = int(st.get("ref8_angle_y", 30))
    rx0, ry0, rsize = ref8_box
    for key, jp_label, sx, sy, _ in reversed(REF8_DIRECTIONS):
        fp = ref8_snapshot_dir / f"{key}.png"
        if not fp.is_file():
            continue
        with Image.open(fp) as im:
            resized = im.convert("RGBA").resize((rsize, rsize), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        canvas.paste(resized, (rx0, ry0))
        ax_s = sx * ax
        ay_s = sy * ay
        layer_name = f"参照_頭部_{jp_label}_X{ax_s:+d}_Y{ay_s:+d}"
        yield {
            "name": layer_name,
            "rgba": np.array(canvas),
            "blend_mode": "normal",
            "opacity": 255,
            "visible": False,
        }


def build_ref8_sheet(st, angle_x=45, angle_y=30, cell_size=512):
    """3x3 の Live2D 頭部8方向参照シートPNGを合成して保存する"""
    ref8_dir = get_ref8_dir()
    if not active_reference_path(st, "ref_8dir", "center"):
        build_head_decollete_ref(st)

    grid_order = [
        ("ul", f"UL  X-{angle_x} / Y+{angle_y}"),
        ("u",  f"UP  X0 / Y+{angle_y}"),
        ("ur", f"UR  X+{angle_x} / Y+{angle_y}"),
        ("l",  f"LEFT  X-{angle_x} / Y0"),
        ("center", "CENTER  X0 / Y0 (REF)"),
        ("r",  f"RIGHT  X+{angle_x} / Y0"),
        ("dl", f"DL  X-{angle_x} / Y-{angle_y}"),
        ("d",  f"DOWN  X0 / Y-{angle_y}"),
        ("dr", f"DR  X+{angle_x} / Y-{angle_y}"),
    ]
    pad = 8
    label_h = 26
    total_w = cell_size * 3 + pad * 4
    total_h = (cell_size + label_h) * 3 + pad * 4
    sheet = Image.new("RGBA", (total_w, total_h), (24, 28, 38, 255))
    draw = ImageDraw.Draw(sheet)

    for idx, (key, label) in enumerate(grid_order):
        r, c = divmod(idx, 3)
        ox = pad + c * (cell_size + pad)
        oy = pad + r * (cell_size + label_h + pad)
        border_col = (124, 108, 255, 255) if key == "center" else (55, 63, 84, 255)
        draw.rectangle([ox - 1, oy - 1, ox + cell_size, oy + cell_size + label_h], fill=(34, 39, 54, 255), outline=border_col, width=2)
        fpath = active_reference_path(st, "ref_8dir", key)
        if fpath:
            with Image.open(fpath) as im:
                cell_im = im.convert("RGBA").resize((cell_size, cell_size), Image.Resampling.LANCZOS)
            sheet.alpha_composite(cell_im, (ox, oy))
        draw.rectangle([ox, oy + cell_size, ox + cell_size, oy + cell_size + label_h], fill=(18, 21, 30, 255))
        draw.text((ox + 10, oy + cell_size + 7), label, fill=(225, 230, 245, 255))

    sheet_path = os.path.join(ref8_dir, "sheet_3x3.png")
    sheet.convert("RGB").save(sheet_path, format="PNG")
    return sheet_path


def build_ref8_orbit_gif(st, angle_x=45, angle_y=30, size=512, show_guides=True):
    """原画(正面)→右→時計回り1周の8方向回転チェック用アニメーションGIFを生成する"""
    ref8_dir = get_ref8_dir()
    if not active_reference_path(st, "ref_8dir", "center"):
        build_head_decollete_ref(st)

    seq = [
        ("center", "CENTER (ORIG)  X0 / Y0"),
        ("r",      f"RIGHT          X+{angle_x} / Y0"),
        ("dr",     f"DOWN-RIGHT     X+{angle_x} / Y-{angle_y}"),
        ("d",      f"DOWN           X0 / Y-{angle_y}"),
        ("dl",     f"DOWN-LEFT      X-{angle_x} / Y-{angle_y}"),
        ("l",      f"LEFT           X-{angle_x} / Y0"),
        ("ul",     f"UP-LEFT        X-{angle_x} / Y+{angle_y}"),
        ("u",      f"UP             X0 / Y+{angle_y}"),
        ("ur",     f"UP-RIGHT       X+{angle_x} / Y+{angle_y}"),
        ("r",      f"RIGHT          X+{angle_x} / Y0"),
    ]
    frames = []
    for key, label in seq:
        fp = active_reference_path(st, "ref_8dir", key)
        if not fp:
            continue
        with Image.open(fp) as im:
            fg = im.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        bg = Image.new("RGBA", (size, size), (28, 32, 42, 255))
        comp = Image.alpha_composite(bg, fg)
        overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        dr = ImageDraw.Draw(overlay)
        if show_guides:
            dr.line([(size // 2, 0), (size // 2, size)], fill=(80, 220, 255, 80), width=1)
            dr.line([(0, int(size * 0.52)), (size, int(size * 0.52))], fill=(80, 220, 255, 80), width=1)
            dr.line([(0, int(size * 0.80)), (size, int(size * 0.80))], fill=(255, 180, 80, 80), width=1)
        dr.rectangle([10, 10, 240, 34], fill=(15, 18, 26, 205), outline=(124, 108, 255, 220), width=1)
        dr.text((18, 17), label, fill=(240, 244, 255, 255))
        frames.append(Image.alpha_composite(comp, overlay).convert("RGB"))

    if not frames:
        raise InvalidProject("GIFを作成する参照画像がありません")
    gif_path = os.path.join(ref8_dir, "head_8dir_orbit.gif")
    frames[0].save(gif_path, save_all=True, append_images=frames[1:], duration=420, loop=0)
    return gif_path


REF_EXPRESSIONS = [
    ("vowel_a",      "母音「あ」",   "MOUTH ONLY — Open 'A' vowel: open the mouth wide in a clean rounded anime 'A' shape showing upper teeth and pink tongue inside. Keep the eyes, eyebrows, gaze, and head angle completely UNCHANGED from the reference."),
    ("vowel_i",      "母音「い」",   "MOUTH ONLY — Wide 'I' vowel: pull the mouth corners slightly wide horizontally in an anime 'I' shape showing clenched upper/lower teeth cleanly. Keep the eyes, eyebrows, gaze, and head angle completely UNCHANGED."),
    ("vowel_u",      "母音「う」",   "MOUTH ONLY — Pursed 'U' vowel: shape the lips into a small, neat, slightly puckered rounded 'U' opening. Keep the eyes, eyebrows, gaze, and head angle completely UNCHANGED."),
    ("vowel_e",      "母音「え」",   "MOUTH ONLY — Medium 'E' vowel: open the mouth moderately wide horizontally in an anime 'E' shape with upper teeth slightly visible and soft inner mouth shadow. Keep the eyes, eyebrows, gaze, and head angle completely UNCHANGED."),
    ("vowel_o",      "母音「お」",   "MOUTH ONLY — Tall oval 'O' vowel: open the mouth in a clean vertically oval rounded 'O' shape with dark inner cavity. Keep the eyes, eyebrows, gaze, and head angle completely UNCHANGED."),
    ("mouth_closed", "口閉じ",       "MOUTH ONLY — Closed mouth: close the mouth cleanly into a single gentle, natural closed lip line (soft slight smile). Keep the eyes, eyebrows, gaze, and head angle completely UNCHANGED."),
    ("eyes_closed",  "両目閉じ",     "EYES ONLY — Both eyes closed (blink): close BOTH eyes peacefully into clean, smooth downward-curved closed eyelash arcs matching the character's lash style (no sclera/iris visible). Keep the mouth and head angle completely UNCHANGED."),
    ("happy",        "喜び",         "FULL EXPRESSION — Joyful happy smile: transform both eyes into bright cheerful upturned smiling closed arcs (or sparkling happy smiling eyes with raised lower lids), raise eyebrows cheerfully, add warm rosy blush, and give a bright happy open smile."),
    ("sad",          "悲しみ",       "FULL EXPRESSION — Sad / troubled: angle inner eyebrows upward in a gentle worried/sad expression, soften and slightly lower upper eyelids with a wistful downcast look, and change the mouth to a small gentle downturned sad curve."),
    ("angry",        "怒り",         "FULL EXPRESSION — Angry: furrow and angle both eyebrows sharply downward toward the center (strong angry V-brows), narrow the eyes with a sharp fierce glare, and change the mouth into a tense gritted or sharp frowning/shouting angry expression."),
    ("surprised",    "驚き",         "FULL EXPRESSION — Surprised: widen both eyes noticeably with slightly contracted pupils, raise both eyebrows high, and open the mouth into a small surprised rounded 'O' shape."),
    ("jitome",       "ジト目",       "FULL EXPRESSION — Deadpan half-lidded 'jitome': lower both upper eyelids into flat, straight horizontal lines covering the upper ~40% of the irises with an unimpressed/cool gaze, flatten both eyebrows horizontally, and close the mouth into a small flat neutral line."),
]
REF_EXPR_MAP = {e[0]: e for e in REF_EXPRESSIONS}
REFERENCE_KEYS = {"ref_8dir": {"center", *REF8_DIR_MAP}, "ref_expr": {"center", *REF_EXPR_MAP}}

TEMPLATE_FACE_EXPR = """Edit this anime character face close-up portrait for a Live2D Cubism facial expression modeling reference sheet.

TARGET EXPRESSION ({jp_label}):
{expr_desc}

STRICT RULES FOR LIVE2D MODELING REFERENCE:
1. EXACT HEAD & HAIR LOCK: Keep the EXACT same camera framing, scale, head angle (front view), face contour, ears, neck, hairstyle, any existing head accessories, and lighting as the reference image. Do NOT move, rotate, zoom, or resize the head or hair.
2. CLEAN EXPRESSION CHANGE: Modify ONLY the facial features required for the target expression (mouth / eyes / eyebrows / blush as specified above) cleanly and naturally in the EXACT same anime art style, lineart weight, and color palette.
3. CLEAN SOLID BACKGROUND: Keep the exact same flat solid pure {bg_hex} background with no text or grid lines.
"""


def get_ref_expr_dir():
    d = os.path.join(PROJ_DIR, "ref_expr")
    os.makedirs(d, exist_ok=True)
    return d


def compute_ref_expr_box(st, w: int, h: int, src: Image.Image = None):
    """顔アップ1:1領域 (x0, y0, size) をターゲットキャンバス (w, h) 上で算出する"""
    crop_scale = max(0.6, min(1.5, float(st.get("ref_expr_crop_scale", 1.0))))
    face_crop = (st.get("recommended_crops") or {}).get("face_zoom")
    if face_crop:
        fx0, fy0, fsize = compute_crop_box(face_crop, w, h)
        cx = fx0 + fsize / 2.0
        cy = fy0 + fsize / 2.0
        size = max(128, int(round(fsize * crop_scale)))
        x0 = max(0, min(w - size, int(round(cx - size / 2.0)))) if size <= w else int(round((w - size) / 2.0))
        y0 = max(0, min(h - size, int(round(cy - size / 2.0)))) if size <= h else int(round((h - size) / 2.0))
        return (x0, y0, size)
    if src is not None:
        bx0, by0, bx1, by1 = get_source_alpha_bbox(src)
        sw, sh = src.size
        sx_r, sy_r = w / max(1, sw), h / max(1, sh)
        bx0, by0, bx1, by1 = bx0 * sx_r, by0 * sy_r, bx1 * sx_r, by1 * sy_r
    else:
        bx0, by0, bx1, by1 = 0, 0, w, h
    bh = max(1.0, by1 - by0)
    cx = (bx0 + bx1) / 2.0
    top_y = max(0, int(round(by0 + bh * 0.03)))
    bot_y = min(h, int(round(by0 + bh * (0.25 * crop_scale))))
    size = max(128, bot_y - top_y)
    x0 = max(0, min(w - size, int(round(cx - size / 2.0)))) if size <= w else int(round((w - size) / 2.0))
    y0 = max(0, min(h - size, top_y)) if size <= h else int(round((h - size) / 2.0))
    return (x0, y0, size)


def build_face_expr_ref(st):
    """顔アップ1:1参照画像を生成し ref_expr/center.png として保存する"""
    src_path = os.path.join(PROJ_DIR, "source.png")
    if not os.path.isfile(src_path):
        raise InvalidProject("先にイラストをアップロードしてください")
    bg_hex = st.get("chroma_key_hex", "#00FF00")
    bg_rgb = hex_to_rgb(bg_hex)
    with Image.open(src_path) as src_im:
        src = src_im.convert("RGBA")
    w, h = src.size
    x0, y0, size = compute_ref_expr_box(st, w, h, src=src)

    center_rgba = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    center_rgba.paste(src, (-x0, -y0))
    ref_dir = get_ref_expr_dir()
    write_reference_image(center_rgba, Path(ref_dir) / "center.png", reference_settings(st, "ref_expr", "center"))

    bg = Image.new("RGBA", (size, size), (*bg_rgb, 255))
    ref_rgb = Image.alpha_composite(bg, center_rgba).convert("RGB")
    return ref_rgb, bg_hex


def iter_ref_expr_psd_layers(st, tw: int, th: int, ref_expr_snapshot_dir: Path, ref_expr_box):
    """生成済みの参考表情画像をPSD最上位の非表示レイヤーとして生成する"""
    if not ref_expr_snapshot_dir.is_dir():
        return
    rx0, ry0, rsize = ref_expr_box
    for key, jp_label, _ in reversed(REF_EXPRESSIONS):
        fp = ref_expr_snapshot_dir / f"{key}.png"
        if not fp.is_file():
            continue
        with Image.open(fp) as im:
            resized = im.convert("RGBA").resize((rsize, rsize), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        canvas.paste(resized, (rx0, ry0))
        yield {
            "name": f"参照_表情_{jp_label}",
            "rgba": np.array(canvas),
            "blend_mode": "normal",
            "opacity": 255,
            "visible": False,
        }


def build_ref_expr_sheet(st, cell_size=440):
    """4x3 の参考表情一覧シートPNGを合成して保存する"""
    ref_dir = get_ref_expr_dir()
    if not active_reference_path(st, "ref_expr", "center"):
        build_face_expr_ref(st)

    cells = [("center", "REF (NEUTRAL)")] + [(k, k.upper()) for k, _, _ in REF_EXPRESSIONS]
    cols = 4
    rows = (len(cells) + cols - 1) // cols
    pad = 8
    label_h = 26
    total_w = cell_size * cols + pad * (cols + 1)
    total_h = (cell_size + label_h) * rows + pad * (rows + 1)
    sheet = Image.new("RGBA", (total_w, total_h), (24, 28, 38, 255))
    draw = ImageDraw.Draw(sheet)

    for idx, (key, label) in enumerate(cells):
        r, c = divmod(idx, cols)
        ox = pad + c * (cell_size + pad)
        oy = pad + r * (cell_size + label_h + pad)
        border_col = (124, 108, 255, 255) if key == "center" else (55, 63, 84, 255)
        draw.rectangle([ox - 1, oy - 1, ox + cell_size, oy + cell_size + label_h], fill=(34, 39, 54, 255), outline=border_col, width=2)
        fpath = active_reference_path(st, "ref_expr", key)
        if fpath:
            with Image.open(fpath) as im:
                cell_im = im.convert("RGBA").resize((cell_size, cell_size), Image.Resampling.LANCZOS)
            sheet.alpha_composite(cell_im, (ox, oy))
        draw.rectangle([ox, oy + cell_size, ox + cell_size, oy + cell_size + label_h], fill=(18, 21, 30, 255))
        draw.text((ox + 10, oy + cell_size + 7), label, fill=(225, 230, 245, 255))

    sheet_path = os.path.join(ref_dir, "sheet_expr.png")
    sheet.convert("RGB").save(sheet_path, format="PNG")
    return sheet_path


UNIVERSAL_PRESET_LAYERS = [
    # --- Head Accessories & Front Hair (8) ---
    ("001_hat", "帽子・頭飾り", "head_crop", "normal",
     "Isolate ONLY the hat / headdress / head ribbon on top of the character's head.",
     "Cleanly finish the inner rim resting against the head."),
    ("002_hairpins", "ヘアピン・前髪飾り", "head_crop", "normal",
     "Isolate ONLY the small hairpins / clips on the front bangs.", "Erase all hair beneath them."),
    ("003_ahoge", "アホ毛・飛び出し毛", "head_crop", "normal",
     "Isolate ONLY the top stray hair strand (ahoge) or loose floating hair wisps sticking out from the top/sides of the head.",
     "Extend the root slightly into the crown for bouncy independent Live2D physics."),
    ("004_hair_hl", "髪ハイライト_天使の輪", "head_crop", "add",
     "Generate ONLY the glossy bright hair highlight ring / specular shine band across the front bangs and crown.", ""),
    ("005_bangs_center", "前髪_中央", "head_crop", "normal",
     "Isolate ONLY the central bangs locks falling over the center of the forehead and between the eyes, WITHOUT hairpins, hair highlights, or side locks.",
     "Complete the top roots smoothly behind the hat and remove hairpins."),
    ("006_side_hair_l", "横髪_向かって左", "head_crop", "normal",
     "Isolate ONLY the face-framing side hair on the VIEWER'S LEFT. Remove every hairpin, bobby pin, crossed clip, ribbon, and other ornament, including pieces laid directly over these locks.",
     "Repaint the hair hidden under each removed accessory with continuous matching strands, color, and shading. Leave no accessory outline or colored mark in the hair, and complete the roots behind the bangs and hat."),
    ("007_side_hair_r", "横髪_向かって右", "head_crop", "normal",
     "Isolate ONLY the face-framing side hair on the VIEWER'S RIGHT. Remove every hairpin, bobby pin, crossed clip, ribbon, and other ornament, including pieces laid directly over these locks.",
     "Repaint the hair hidden under each removed accessory with continuous matching strands, color, and shading. Leave no accessory outline or colored mark in the hair, and complete the roots behind the bangs and hat."),
    ("007b_hair_crown", "頭頂部・側頭上部", "head_crop", "normal",
     "Isolate ONLY the top crown, hair-parting dome, and upper-left / upper-right scalp hair sitting ABOVE the bangs / air-intakes and wrapping back toward the twintail / side-tail tie roots (WITHOUT dangling front bangs tips, cheek-framing side locks, hairpins, ribbons, or the twintails themselves).",
     "Smoothly complete the continuous rounded top-and-upper-side head hair cap behind the bangs roots, hairpins, and ribbons so downward Y-axis tilt, bangs sway, and twintail movement never expose a seam at the top or upper sides of the head."),
    ("008_shadow_bangs", "影_前髪落ち影", "face_zoom", "multiply",
     "Generate ONLY the soft cast shadow that the front bangs and side hair cast onto the forehead, upper cheeks, and temples.", ""),

    # --- High-Articulation Eyes L/R (16) ---
    ("009_brow_l", "眉_向かって左", "face_zoom", "normal",
     "Isolate ONLY the single eyebrow on the VIEWER'S LEFT side.", "Complete the full eyebrow stroke where occluded by bangs."),
    ("010_brow_r", "眉_向かって右", "face_zoom", "normal",
     "Isolate ONLY the single eyebrow on the VIEWER'S RIGHT side.", "Complete the full eyebrow stroke where occluded by bangs."),
    ("011_crease_l", "二重線_向かって左", "face_zoom", "normal",
     "Isolate ONLY the thin upper eyelid crease line above the eye on the VIEWER'S LEFT side.",
     "Keep only the delicate crease line; erase lashes, eyebrows, and skin."),
    ("012_crease_r", "二重線_向かって右", "face_zoom", "normal",
     "Isolate ONLY the thin upper eyelid crease line above the eye on the VIEWER'S RIGHT side.",
     "Keep only the delicate crease line; erase lashes, eyebrows, and skin."),
    ("013_lash_upper_l", "上まつ毛_向かって左", "face_zoom", "normal",
     "Isolate ONLY the upper eyelash arch and outer lash wing of the eye on the VIEWER'S LEFT side (WITHOUT crease, lower lash, sclera, or iris).",
     "Keep crisp clean edges for blinking and eye-smile deformation."),
    ("014_lash_upper_r", "上まつ毛_向かって右", "face_zoom", "normal",
     "Isolate ONLY the upper eyelash arch and outer lash wing of the eye on the VIEWER'S RIGHT side (WITHOUT crease, lower lash, sclera, or iris).",
     "Keep crisp clean edges for blinking and eye-smile deformation."),
    ("015_lash_lower_l", "下まつ毛・涙袋_向かって左", "face_zoom", "normal",
     "Isolate ONLY the lower eyelash line and subtle lower-lid/under-eye line of the eye on the VIEWER'S LEFT side.",
     "Erase upper lash, sclera, iris, and face skin completely."),
    ("016_lash_lower_r", "下まつ毛・涙袋_向かって右", "face_zoom", "normal",
     "Isolate ONLY the lower eyelash line and subtle lower-lid/under-eye line of the eye on the VIEWER'S RIGHT side.",
     "Erase upper lash, sclera, iris, and face skin completely."),
    ("017_eye_hl_l", "瞳ハイライト_向かって左", "face_zoom", "add",
     "Generate ONLY the bright white specular catchlights and sparkles inside the eye on the VIEWER'S LEFT side.", ""),
    ("018_eye_hl_r", "瞳ハイライト_向かって右", "face_zoom", "add",
     "Generate ONLY the bright white specular catchlights and sparkles inside the eye on the VIEWER'S RIGHT side.", ""),
    ("019_pupil_l", "瞳孔_向かって左", "face_zoom", "normal",
     "Isolate ONLY the central dark pupil core inside the iris of the eye on the VIEWER'S LEFT side (for pupil dilation and eye physics).",
     "Keep clean oval pupil core without white catchlights or outer iris ring."),
    ("020_pupil_r", "瞳孔_向かって右", "face_zoom", "normal",
     "Isolate ONLY the central dark pupil core inside the iris of the eye on the VIEWER'S RIGHT side (for pupil dilation and eye physics).",
     "Keep clean oval pupil core without white catchlights or outer iris ring."),
    ("021_iris_l", "虹彩ベース_向かって左", "face_zoom", "normal",
     "Isolate and complete the FULL UNBROKEN OVAL colored iris disc of the eye on the VIEWER'S LEFT side, WITHOUT white catchlights, eyelashes, or dark central pupil.",
     "CRITICAL: Reconstruct the ENTIRE smooth rounded top arc of the oval/ellipse iris that is occluded behind the upper eyelashes so the iris forms a complete, unbroken full oval (NEVER cut off or flat at the top), and fill the center smoothly so the separate pupil layer can dilate and track freely."),
    ("022_iris_r", "虹彩ベース_向かって右", "face_zoom", "normal",
     "Isolate and complete the FULL UNBROKEN OVAL colored iris disc of the eye on the VIEWER'S RIGHT side, WITHOUT white catchlights, eyelashes, or dark central pupil.",
     "CRITICAL: Reconstruct the ENTIRE smooth rounded top arc of the oval/ellipse iris that is occluded behind the upper eyelashes so the iris forms a complete, unbroken full oval (NEVER cut off or flat at the top), and fill the center smoothly so the separate pupil layer can dilate and track freely."),
    ("023_sclera_l", "白目_向かって左", "face_zoom", "normal",
     "Isolate ONLY the white sclera (with soft upper lid shadow gradient) of the eye on the VIEWER'S LEFT side, expanded into a slightly LARGER smooth eyeball-white shape.",
     "Remove iris, pupil, and eyelashes completely. Expand the white sclera generously BEYOND the visible eye opening (extend upward behind the upper eyelash, downward slightly past the lower lash, and slightly wider at both corners) so Live2D eye-tracking clipping and blinking never expose gaps."),
    ("024_sclera_r", "白目_向かって右", "face_zoom", "normal",
     "Isolate ONLY the white sclera (with soft upper lid shadow gradient) of the eye on the VIEWER'S RIGHT side, expanded into a slightly LARGER smooth eyeball-white shape.",
     "Remove iris, pupil, and eyelashes completely. Expand the white sclera generously BEYOND the visible eye opening (extend upward behind the upper eyelash, downward slightly past the lower lash, and slightly wider at both corners) so Live2D eye-tracking clipping and blinking never expose gaps."),

    # --- Nose, High-Articulation Mouth & Blush (8) ---
    ("025_nose", "鼻", "face_zoom", "normal",
     "Isolate ONLY the tiny nose line/dot and subtle nose shadow.", "Keep exact scale and position for X-axis parallax."),
    ("026_mouth_upper_lip", "口_上唇ライン", "face_zoom", "normal",
     "Isolate ONLY the upper lip outline curve and mouth corners.", "Erase lower lip, teeth, tongue, inner mouth, and face skin."),
    ("027_mouth_lower_lip", "口_下唇ライン", "face_zoom", "normal",
     "Isolate ONLY the lower lip outline curve and subtle lower-lip shine/shadow.", "Erase upper lip, teeth, tongue, inner mouth, and face skin."),
    ("028_mouth_teeth_upper", "口_上の歯", "face_zoom", "normal",
     "Isolate ONLY the white upper teeth strip inside the mouth.", "Extend slightly upward by a few pixels for Live2D clipping/masking."),
    ("029_mouth_teeth_lower", "口_下の歯", "face_zoom", "normal",
     "Isolate or generate ONLY a clean subtle white lower teeth strip inside the lower mouth for wide open vowel expressions.",
     "Keep soft and understated matching the art style."),
    ("030_mouth_tongue", "口_舌", "face_zoom", "normal",
     "Isolate ONLY the pink tongue inside the mouth, separated from the dark back mouth cavity.",
     "Complete the full rounded tongue shape smoothly so it can move independently during speech."),
    ("031_mouth_cavity", "口_口内奥", "face_zoom", "normal",
     "Isolate ONLY the dark shadowed inner mouth cavity background behind the teeth and tongue.",
     "Fill solidly without teeth, tongue, or outer lip lines."),
    ("032_blush", "頬チーク", "face_zoom", "multiply",
     "Generate ONLY the soft rosy cheek blush gradients on both cheeks.", ""),

    # --- Face Base & X-Rotation Wrap-Around (5) ---
    ("033_face_base", "顔ベース_輪郭のみ", "face_zoom", "normal",
     "Isolate ONLY the character's head/face skin base (forehead to chin jawline) WITHOUT eyes, eyebrows, nose, mouth, blush, ears, hair, or neck.",
     "Fill forehead, eye, and mouth areas seamlessly with smooth matching skin shading. End cleanly at the chin jawline."),
    ("034_ear_l", "耳_向かって左_X回転用", "face_zoom", "normal",
     "Generate ONLY a matching anime-style human ear on the VIEWER'S LEFT side of the head at eye-to-nose height.",
     "Even if hidden by hair, generate the complete ear at the anatomical position for Live2D X-axis rotation."),
    ("035_ear_r", "耳_向かって右_X回転用", "face_zoom", "normal",
     "Generate ONLY a matching anime-style human ear on the VIEWER'S RIGHT side of the head at eye-to-nose height.",
     "Even if hidden by hair, generate the complete ear at the anatomical position for Live2D X-axis rotation."),
    ("036_temple_l", "側頭部もみあげ_向かって左", "head_crop", "normal",
     "Generate ONLY the inner temple/sideburn wrap-around hair layer on the VIEWER'S LEFT side between the ear and cheek.",
     "Prevents gaps during X-axis head rotation."),
    ("037_temple_r", "側頭部もみあげ_向かって右", "head_crop", "normal",
     "Generate ONLY the inner temple/sideburn wrap-around hair layer on the VIEWER'S RIGHT side between the ear and cheek.",
     "Prevents gaps during X-axis head rotation."),

    # --- Neck, Articulated Arms & Upper Body (11) ---
    ("038_arm_l_forearm", "腕_前腕・手_向かって左", "upper_crop", "normal",
     "Isolate ONLY the forearm, wrist cuff, and hand on the VIEWER'S LEFT side (from elbow to fingertips).",
     "Round the elbow joint cap cleanly for seamless elbow bending."),
    ("039_arm_r_forearm", "腕_前腕・手_向かって右", "upper_crop", "normal",
     "Isolate ONLY the forearm, wrist cuff, and hand on the VIEWER'S RIGHT side (from elbow to fingertips).",
     "Round the elbow joint cap cleanly for seamless elbow bending."),
    ("040_outer_front", "アウター・ケープ_表", "upper_crop", "normal",
     "Isolate ONLY the outer front garment / cape / jacket and collar bow.",
     "Inpaint any area covered by raised hands or hair. Do NOT include inner lining."),
    ("041_shadow_neck", "影_首影", "face_zoom", "multiply",
     "Generate ONLY the soft chin/head cast shadow falling onto the upper neck.", ""),
    ("042_neck", "首・鎖骨_独立パーツ", "face_zoom", "normal",
     "Isolate ONLY the character's neck and upper collarbone skin base, completely separated from the head.",
     "Extend far upward behind the chin and downward behind the collar so tilting the head never exposes gaps."),
    ("043_arm_l_upper", "腕_上腕・肩_向かって左", "upper_crop", "normal",
     "Isolate ONLY the shoulder and upper arm/sleeve on the VIEWER'S LEFT side (above the elbow, WITHOUT forearm/hand).",
     "Round both the shoulder cap behind the torso/cape and the lower elbow cap for gapless articulation."),
    ("044_arm_r_upper", "腕_上腕・肩_向かって右", "upper_crop", "normal",
     "Isolate ONLY the shoulder and upper arm/sleeve on the VIEWER'S RIGHT side (above the elbow, WITHOUT forearm/hand).",
     "Round both the shoulder cap behind the torso/cape and the lower elbow cap for gapless articulation."),
    ("045_waist_ribbon", "腰リボン・ベルト飾り", "upper_crop", "normal",
     "Isolate ONLY the central waist bow/ribbon/belt and any hanging charms.", "Keep crisp edges."),
    ("046_shadow_cape", "影_ケープ落ち影", "upper_crop", "multiply",
     "Generate ONLY the soft cast shadow that the cape/collar/outer garment casts onto the torso and sleeves underneath.", ""),
    ("047_torso_chest", "胴体_胸部・トップス上", "upper_crop", "normal",
     "Isolate ONLY the upper chest / bust portion of the central torso garment (from collarbone to under-bust/mid-torso).",
     "Inpaint areas occluded by collar, ribbons, hair, or arms, and cleanly fill underarm/armpit sides for breathing and body twist."),
    ("048_torso_waist", "胴体_腹部・腰", "upper_crop", "normal",
     "Isolate ONLY the lower torso / midriff / waist section below the chest down to the hip/skirt waist line.",
     "Extend slightly upward behind the chest and downward behind the waist belt/skirt for 3D body X/Z twist."),

    # --- Lower Body & Split Legs/Boots (8) ---
    ("049_skirt_front", "スカート・ボトムス_表", "lower_crop", "normal",
     "Isolate ONLY the front layered skirt / pants / lower garment including decorative side ribbons.",
     "Inpaint upper waist edge behind the waist ribbon."),
    ("050_shadow_skirt", "影_スカート落ち影", "lower_crop", "multiply",
     "Generate ONLY the soft cast shadow that the skirt hem casts onto the upper leg segments.", ""),
    ("051_outer_inner", "アウター・ケープ_裏地_X回転用", "upper_crop", "normal",
     "Generate ONLY the shadowed inner lining of the cape/outer garment visible behind the torso during X-axis rotation.",
     "Bridge smoothly behind torso/arms."),
    ("052_skirt_inner", "スカート_裏地_X回転用", "lower_crop", "normal",
     "Generate ONLY the shadowed inner back fabric of the skirt visible behind the upper leg segments during sway/X-axis rotation.",
     "Extend smoothly behind the legs."),
    ("053_boot_l", "靴・ブーツ_向かって左", "lower_crop", "normal",
     "Isolate ONLY the single shoe / boot on the VIEWER'S LEFT side.", "Keep exact sole perspective and clean top cuff."),
    ("054_boot_r", "靴・ブーツ_向かって右", "lower_crop", "normal",
     "Isolate ONLY the single shoe / boot on the VIEWER'S RIGHT side.", "Keep exact sole perspective and clean top cuff."),
    ("055_leg_l", "脚・タイツ_向かって左", "lower_crop", "normal",
     "Isolate ONLY the single leg (upper leg segment, knee, lower leg, legwear/socks) on the VIEWER'S LEFT side.",
     "Add a small top overlap margin for 2D rigging and extend the ankle slightly into the shoe cuff."),
    ("056_leg_r", "脚・タイツ_向かって右", "lower_crop", "normal",
     "Isolate ONLY the single leg (upper leg segment, knee, lower leg, legwear/socks) on the VIEWER'S RIGHT side.",
     "Add a small top overlap margin for 2D rigging and extend the ankle slightly into the shoe cuff."),

    # --- Back Hair & Back Accessories (2) ---
    (BACK_HAIR_PRESET_ID, "後ろ髪", "head_crop", "normal",
     "Draw one compact, rounded rear-hair base, from the rear crown to the nape. Keep its silhouette within the head's width, behind both ears. End at the upper neck just below the chin and above the shoulders, with a short, softly rounded nape edge. Omit both twintails and their roots, all long hanging hair, bangs, cheek-framing strands, clips, and ribbons.",
     "Paint solid opaque hair throughout the closed silhouette, including the area hidden by the forehead, eyes, cheeks, and jaw. Carry the fill smoothly down to the nape. Preserve a continuous interior under the face, with no cutout, drawn fringe, or face-shaped opening."),
    ("058_back_acc", "背面パーツ_羽・尻尾等", "full_body", "normal",
     "Isolate ONLY back accessories such as wings, tail, or back cape, keeping exact original angle and silhouette.",
     "Extend inner roots slightly behind the back/shoulders."),
]


SPLIT_PLANNER_PROMPT = """You are a senior Live2D Cubism rigger.
The attached image shows ONE already-isolated Live2D part ("{parent_name}").
Design 2 to 5 finer sub-parts to split this single part for higher Live2D articulation (e.g., separating ribbons/accessories from cloth/hair, separating foreground/background layers, separating left/right symmetric pieces, or separating cast shadows).
{manual_hint}

Output strictly valid JSON:
{{
  "sub_layers_front_to_back": [
    {{
      "suffix": "short_ascii_id",
      "name_jp": "日本語サブパーツ名",
      "blend_mode": "normal|multiply|add",
      "part_task": "Exact English instruction describing ONLY which sub-part of this isolated image to keep (use VIEWER'S LEFT / VIEWER'S RIGHT)",
      "inpaint_instruction": "Exact English instruction to cleanly inpaint areas hidden behind foreground sub-parts"
    }}
  ]
}}
"""


API_RESOLUTIONS = ("auto", "1K", "2K", "4K", "8K")
PART_CROP_MODES = ("off", "local", "context")


def default_state():
    return {
        "project_id": "",
        "project_name": "",
        "source_exists": False,
        "width": 0,
        "height": 0,
        "resolution": "orig",  # PSD canvas size
        "api_resolution": "auto",
        "native_alpha": True,
        "use_part_crops": True,
        "smart_res": True,     # Auto-select minimum needed API imageSize per part to save cost
        "chroma_key_hex": "#00FF00",
        "recommended_crops": {
            "face_zoom": [0.32, 0.04, 0.36],
            "head_crop": [0.16, 0.0, 0.68],
            "upper_crop": [0.06, 0.17, 0.88],
            "lower_crop": [0.14, 0.50, 0.72],
        },
        "layers": [],
        "legacy_reference_settings": {},
    }


def choose_api_image_size(target_long_px, requested_res, blend="normal"):
    if requested_res not in API_RESOLUTIONS:
        raise InvalidProject("API生成サイズが無効です")
    if requested_res != "auto":
        return requested_res
    # High-resolution generation is available explicitly. Automatic sizing tops out at 4K.
    if blend in ("multiply", "add", "screen"):
        return "1K" if target_long_px <= 2048 else "2K"
    if target_long_px <= 1024:
        return "1K"
    if target_long_px <= 2048:
        return "2K"
    return "4K"


def get_target_canvas_size(st, override_res=None):
    w, h = st["width"], st["height"]
    res = override_res or st.get("resolution", "orig")
    long_edge_map = {"2K": 2048, "4K": 4096, "8K": 8192}
    if res not in long_edge_map or w == 0 or h == 0:
        return w, h
    target_long = long_edge_map[res]
    scale = target_long / max(w, h)
    return max(1, int(round(w * scale))), max(1, int(round(h * scale)))


def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            st = json.load(f)
        if "legacy_reference_settings" not in st:
            st["legacy_reference_settings"] = default_reference_settings(st)
        return st
    return default_state()


def save_state(st):
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)


WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_project_id(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name.strip())
    cleaned = cleaned.strip(" .")
    if not cleaned or cleaned.upper() in WINDOWS_RESERVED:
        cleaned = f"project_{int(time.time())}"
    return cleaned[:80]


def safe_project_dir(pid: str) -> str:
    if not pid or "/" in pid or "\\" in pid or ".." in pid or pid in (".", ".."):
        raise ValueError("無効なプロジェクトIDです")
    base = os.path.abspath(PROJECTS_DIR)
    target = os.path.abspath(os.path.join(base, pid))
    if not target.startswith(base + os.sep):
        raise ValueError("無効なプロジェクトパスです")
    return target


def clear_working_project():
    change_reference_workspace()
    reset_preview_cache()
    for name in os.listdir(PROJ_DIR):
        p = os.path.join(PROJ_DIR, name)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                os.remove(p)
            except OSError:
                pass
    os.makedirs(PARTS_OUT_DIR, exist_ok=True)
    os.makedirs(THUMBS_OUT_DIR, exist_ok=True)
    os.makedirs(RAW_OUT_DIR, exist_ok=True)


def copy_project_files(src_dir: str, dst_dir: str, exclude_names=None):
    exclude = set(exclude_names or ())
    os.makedirs(dst_dir, exist_ok=True)
    for name in os.listdir(src_dir):
        if name in exclude or name.lower().endswith(".psd"):
            continue
        sp = os.path.join(src_dir, name)
        dp = os.path.join(dst_dir, name)
        if os.path.isdir(sp):
            if os.path.exists(dp):
                shutil.rmtree(dp)
            shutil.copytree(sp, dp)
        elif os.path.isfile(sp):
            shutil.copy2(sp, dp)


def generate_project_thumb(proj_dir: str):
    src_path = os.path.join(proj_dir, "source.png")
    if not os.path.exists(src_path):
        return
    try:
        img = Image.open(src_path).convert("RGBA")
        img.thumbnail((160, 160), Image.Resampling.LANCZOS)
        img.save(os.path.join(proj_dir, "thumb_source.png"), format="PNG")
    except Exception:
        pass


def list_saved_projects():
    os.makedirs(PROJECTS_DIR, exist_ok=True)
    items = []
    for pid in os.listdir(PROJECTS_DIR):
        pdir = os.path.join(PROJECTS_DIR, pid)
        meta_path = os.path.join(pdir, "project.json")
        if not os.path.isdir(pdir) or not os.path.exists(meta_path):
            continue
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            continue
        layers = st.get("layers", [])
        parts_dir = os.path.join(pdir, "parts")
        gen_count = 0
        if os.path.isdir(parts_dir):
            gen_count = sum(1 for l in layers if os.path.exists(os.path.join(parts_dir, f"{l.get('id', '')}.png")))
        updated_at = st.get("updated_at") or os.path.getmtime(meta_path)
        items.append({
            "id": pid,
            "name": st.get("project_name") or pid,
            "width": st.get("width", 0),
            "height": st.get("height", 0),
            "layer_count": len(layers),
            "generated_count": gen_count,
            "has_source": os.path.exists(os.path.join(pdir, "source.png")),
            "updated_at": updated_at,
        })
    items.sort(key=lambda x: x["updated_at"], reverse=True)
    return items


def hex_to_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def make_part_square_ref(part_path: str, tw: int, th: int, bg_hex: str, transparent=False):
    """すでに生成済みのパーツ画像を、そのパーツを囲む正方形領域(1:1)で切り出してクロマキー合成する"""
    img = Image.open(part_path).convert("RGBA")
    if img.size != (tw, th):
        img = img.resize((tw, th), Image.Resampling.LANCZOS)
    arr = np.array(img)
    ys, xs = np.where(arr[:, :, 3] > 10)
    if len(xs) == 0:
        raise RuntimeError("分割元のパーツ画像が空です")
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    bw, bh = x1 - x0, y1 - y0
    side = int(round(max(bw, bh) * 1.35))
    side = max(128, min(side, min(tw, th)))
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    sx0 = max(0, min(tw - side, cx - side // 2))
    sy0 = max(0, min(th - side, cy - side // 2))

    crop_rgba = img.crop((sx0, sy0, sx0 + side, sy0 + side))
    if transparent:
        return crop_rgba, (sx0, sy0, side)
    bg_rgb = hex_to_rgb(bg_hex)
    bg = Image.new("RGBA", (side, side), (*bg_rgb, 255))
    ref_rgb = Image.alpha_composite(bg, crop_rgba).convert("RGB")
    return ref_rgb, (sx0, sy0, side)


def compute_crop_box(norm_box, w: int, h: int):
    xn, yn, sn = float(norm_box[0]), float(norm_box[1]), float(norm_box[2])
    sn = max(0.05, min(2.5, sn))
    size = max(64, int(round(sn * min(w, h))))
    if size <= w:
        x0 = max(0, min(w - size, int(round(xn * w))))
    else:
        # Center horizontally with chroma-key side padding when square crop is wider than canvas
        x0 = int(round((w - size) / 2))
    if size <= h:
        y0 = max(0, min(h - size, int(round(yn * h))))
    else:
        y0 = int(round((h - size) / 2))
    return (x0, y0, size)


def valid_part_bbox(box):
    return (isinstance(box, list) and len(box) == 4
            and all(valid_number(n, 0, 1000) for n in box)
            and box[0] < box[2] and box[1] < box[3])


def compute_part_crop_box(bbox, w, h):
    if not valid_part_bbox(bbox) or min(w, h) <= 0:
        return None
    y0, x0, y1, x1 = bbox
    part_long = max((x1 - x0) * w, (y1 - y0) * h) / 1000
    # A tight box locates the part. The actual input also carries surrounding detail.
    if part_long > min(w, h) * 0.4:
        return None
    side = min(w, h, max(64, math.ceil(min(w, h) * 0.16), math.ceil(part_long * 1.65)))
    x = max(0, min(w - side, round((x0 + x1) * w / 2000 - side / 2)))
    y = max(0, min(h - side, round((y0 + y1) * h / 2000 - side / 2)))
    return x, y, side


def active_part_crop(st, layer):
    mode = layer.get("part_crop_mode", "off")
    if mode not in ("local", "context") or layer.get("source_part_id") or layer.get("blend_mode", "normal") != "normal":
        return None
    return compute_part_crop_box(layer.get("part_bbox"), st["width"], st["height"])


def clear_part_crops(st):
    for layer in st["layers"]:
        layer.pop("part_bbox", None)
        layer.pop("part_crop_mode", None)


def get_source_alpha_bbox(src: Image.Image):
    w, h = src.size
    arr = np.array(src.convert("RGBA"))
    ys, xs = np.where(arr[:, :, 3] > 10)
    if len(xs) == 0:
        return (0, 0, w, h)
    return (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)


def compute_auto_fit_crops(src: Image.Image) -> dict:
    """立ち絵のキャラ領域から見切れのない4つの1:1クロップ領域を自動算出する"""
    w, h = src.size
    bx0, by0, bx1, by1 = get_source_alpha_bbox(src)
    bw, bh = max(1, bx1 - bx0), max(1, by1 - by0)
    cx = (bx0 + bx1) / 2.0
    m = max(1, min(w, h))

    def make_box(top_y, bot_y):
        need_h = max(64.0, bot_y - top_y)
        sn = min(2.5, need_h / m)
        size = sn * m
        x0 = max(0.0, min(w - size, cx - size / 2.0)) if size <= w else (w - size) / 2.0
        y0 = max(0.0, min(h - size, top_y)) if size <= h else (h - size) / 2.0
        return [round(x0 / w, 3), round(y0 / h, 3), round(sn, 3)]

    pad = bh * 0.02
    face_top = max(0.0, by0 + bh * 0.03)
    face_bot = min(float(h), by0 + bh * 0.25)
    head_top = max(0.0, by0 - pad)
    head_bot = min(float(h), by0 + bh * 0.36)
    # Generous overlap (~25%+ of height) between upper_crop (8%..65%) and lower_crop (38%..100%)
    # Uses chroma-key left/right padding automatically on tall standing images so nothing is cut off
    upper_top = max(0.0, by0 + bh * 0.08)
    upper_bot = min(float(h), by0 + bh * 0.65)
    lower_top = max(0.0, by0 + bh * 0.38)
    lower_bot = min(float(h), by1 + pad)
    lower_need = max(64.0, lower_bot - lower_top)
    lower_sn = min(2.5, lower_need / m)
    lower_size = lower_sn * m
    lower_y0 = max(0.0, min(h - lower_size, lower_bot - lower_size)) if lower_size <= h else (h - lower_size) / 2.0
    lower_x0 = max(0.0, min(w - lower_size, cx - lower_size / 2.0)) if lower_size <= w else (w - lower_size) / 2.0

    return {
        "face_zoom": make_box(face_top, face_bot),
        "head_crop": make_box(head_top, head_bot),
        "upper_crop": make_box(upper_top, upper_bot),
        "lower_crop": [round(lower_x0 / w, 3), round(lower_y0 / h, 3), round(lower_sn, 3)],
    }


def ensure_lower_crop_covers_bottom(crops_dict: dict, src: Image.Image) -> dict:
    """AI設計の upper_crop / lower_crop が縦長画像で足先や腰回りを見切らないよう自動補正する"""
    w, h = src.size
    _, by0, _, by1 = get_source_alpha_bbox(src)
    bh = max(1, by1 - by0)
    m = max(1, min(w, h))

    # 1. Ensure lower_crop covers from at least ~40% height down to bottom of feet (+ margin)
    if "lower_crop" in crops_dict:
        need_bottom = min(h, by1 + max(8, int(h * 0.01)))
        target_top = max(0, int(by0 + bh * 0.38))
        xn, yn, sn = [float(v) for v in crops_dict["lower_crop"]]
        x0, y0, size = compute_crop_box([xn, yn, sn], w, h)
        if y0 + size < need_bottom or y0 > int(by0 + bh * 0.44):
            new_size = min(int(m * 2.5), max(size, need_bottom - target_top))
            sn = round(new_size / m, 3)
            new_y0 = max(0, need_bottom - new_size)
            yn = round(new_y0 / max(1, h), 3)
            crops_dict["lower_crop"] = [round(xn, 3), yn, sn]

    # 2. Ensure upper_crop extends down far enough to overlap generously with lower_crop (at least ~58% height)
    if "upper_crop" in crops_dict:
        need_upper_bot = min(h, int(by0 + bh * 0.60))
        xn, yn, sn = [float(v) for v in crops_dict["upper_crop"]]
        x0, y0, size = compute_crop_box([xn, yn, sn], w, h)
        if y0 + size < need_upper_bot:
            new_size = min(int(m * 2.5), need_upper_bot - y0)
            sn = round(new_size / m, 3)
            crops_dict["upper_crop"] = [round(xn, 3), round(yn, 3), sn]

    return crops_dict


def load_chroma_background(project_dir, bg_hex):
    with Image.open(os.path.join(project_dir, "source.png")) as image:
        src = image.convert("RGBA")
    bg_rgb = hex_to_rgb(bg_hex)
    bg = Image.new("RGBA", src.size, (*bg_rgb, 255))
    return Image.alpha_composite(bg, src).convert("RGB")


def crop_reference(full_bg, crop_box, bg_hex):
    x0, y0, size = crop_box
    crop = Image.new("RGB", (size, size), hex_to_rgb(bg_hex))
    crop.paste(full_bg, (-x0, -y0))
    return crop


# These ratios are shared by the image models offered in the GUI.
FULL_IMAGE_RATIOS = ((1, 1), (2, 3), (3, 2), (3, 4), (4, 3), (4, 5), (5, 4), (9, 16), (16, 9), (21, 9))


def pad_to_model_aspect(image, background):
    w, h = image.size
    rw, rh = min(FULL_IMAGE_RATIOS, key=lambda pair: abs(math.log(w * pair[1] / (h * pair[0]))))
    unit = max(math.ceil(w / rw), math.ceil(h / rh))
    pw, ph = unit * rw, unit * rh
    x, y = (pw - w) // 2, (ph - h) // 2
    frame = (x / pw, y / ph, (x + w) / pw, (y + h) / ph)
    if (pw, ph) == (w, h):
        return image, f"{rw}:{rh}", None
    padded = Image.new(image.mode, (pw, ph), background)
    padded.paste(image, (x, y))
    return padded, f"{rw}:{rh}", frame


def resize_generated_image(image, size, frame=None):
    box = None
    if frame:
        w, h = image.size
        box = (frame[0] * w, frame[1] * h, frame[2] * w, frame[3] * h)
        x0, y0, x1, y1 = rounded = tuple(round(edge) for edge in box)
        if (x1 - x0, y1 - y0) == size and all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(box, rounded)):
            return image.crop(rounded)
    return image.resize(size, Image.Resampling.LANCZOS, box=box)


def build_bg_and_crops(st, project_dir=None):
    project_dir = PROJ_DIR if project_dir is None else project_dir
    if not os.path.exists(os.path.join(project_dir, "source.png")):
        return None, {}
    bg_hex = st.get("chroma_key_hex", "#00FF00")
    full_bg = load_chroma_background(project_dir, bg_hex)
    full_bg.save(os.path.join(project_dir, "source_bg.png"))

    crops = {}
    for key, norm_box in st.get("recommended_crops", {}).items():
        box = compute_crop_box(norm_box, *full_bg.size)
        crop_img = crop_reference(full_bg, box, bg_hex)
        crop_img.save(os.path.join(project_dir, f"crop_{key}.png"))
        crops[key] = (crop_img, box)
    return full_bg, crops


MAX_ZIP_SIZE = 512 * 1024**2
MAX_ZIP_EXPANDED_SIZE = 1024**3
MAX_PROJECT_PIXELS = 8192**2
PROJECT_PNGS = {"source.png", "source_orig.png", "source_bg.png", "composite.png"}
PROJECT_IMAGE_DIRS = {"parts", "raw", "thumbs", *REFERENCE_KEYS}
PROJECT_LOCK = threading.RLock()
PSD_EXPORT_LOCK = threading.Lock()
MAX_BATCH_PARALLEL = 70
BASE_BATCH_REQUESTS_PER_MINUTE = 50
BATCH_SEND_TIMES = deque()
BATCH_RATE_LOCK = threading.Lock()
CURRENT_BATCH = None


class InvalidProject(ValueError):
    pass


def valid_image_id(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[\w-]{1,200}", value) is not None
        and value.upper() not in WINDOWS_RESERVED
        and re.fullmatch(r"(?:COM|LPT)[¹²³]", value, flags=re.IGNORECASE) is None
    )


def validate_layers(layers):
    if not isinstance(layers, list) or len(layers) > 512:
        raise InvalidProject("レイヤー一覧が無効です")
    ids = set()
    for layer in layers:
        if not isinstance(layer, dict) or not valid_image_id(layer.get("id")):
            raise InvalidProject("レイヤーIDが無効です")
        lid = layer["id"].casefold()
        if lid in ids:
            raise InvalidProject("同じIDのレイヤーが複数あります")
        ids.add(lid)
        if layer.get("source_part_id") and not valid_image_id(layer["source_part_id"]):
            raise InvalidProject("親レイヤーIDが無効です")
        for field in ("name_jp", "part_task", "inpaint_instruction", "crop_source", "blend_mode"):
            if field in layer and not isinstance(layer[field], str):
                raise InvalidProject("レイヤー設定が無効です")
        if not isinstance(layer.get("name_jp"), str):
            raise InvalidProject("レイヤー名がありません")
        if layer.get("api_resolution", "inherit") not in ("inherit", *API_RESOLUTIONS):
            raise InvalidProject("レイヤーのAPI生成サイズが無効です")
        if layer.get("part_crop_mode", "off") not in PART_CROP_MODES:
            raise InvalidProject("パーツ別クロップの参照設定が無効です")
        if "part_bbox" in layer and not valid_part_bbox(layer["part_bbox"]):
            raise InvalidProject("パーツ別クロップの範囲が無効です")
        for field, low, high in (
            ("offset_x", -1_000_000, 1_000_000), ("offset_y", -1_000_000, 1_000_000),
            ("scale", 0.1, 3), ("opacity", 0, 255),
        ):
            if field in layer and not valid_number(layer[field], low, high):
                raise InvalidProject("レイヤーの位置・倍率・不透明度が無効です")


def valid_number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def validate_crops(crops):
    if not isinstance(crops, dict) or len(crops) > 4:
        raise InvalidProject("クロップ設定が無効です")
    crop_names = default_state()["recommended_crops"]
    for key, box in crops.items():
        if key not in crop_names or (
            not isinstance(box, list) or len(box) != 3
            or not all(valid_number(n, -100, 100) for n in box)
        ):
            raise InvalidProject("クロップ設定が無効です")


def project_zip_file(path):
    parts = path.split("/")
    if len(parts) == 1:
        return path == "project.json" or path in PROJECT_PNGS or (
            path.startswith("crop_") and path.endswith(".png")
            and path[5:-4] in default_state()["recommended_crops"]
        )
    if len(parts) == 2 and parts[0] in REFERENCE_KEYS:
        return parts[1].endswith(".png") and parts[1][:-4] in REFERENCE_KEYS[parts[0]]
    return (
        len(parts) == 2 and parts[0] in PROJECT_IMAGE_DIRS
        and parts[1].endswith(".png") and valid_image_id(parts[1][:-4])
    )


def validate_zip_project(staged):
    with (staged / "project.json").open(encoding="utf-8") as f:
        saved = json.load(f)
    if not isinstance(saved, dict):
        raise InvalidProject("プロジェクト設定が無効です")
    st = default_state()
    st.update(saved)
    validate_layers(st["layers"])
    validate_crops(st["recommended_crops"])
    if not isinstance(st["chroma_key_hex"], str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", st["chroma_key_hex"]):
        raise InvalidProject("背景色が無効です")
    if not isinstance(st["project_name"], str) or not isinstance(st["project_id"], str):
        raise InvalidProject("プロジェクト名またはIDが無効です")
    if type(st["source_exists"]) is not bool:
        raise InvalidProject("元画像の設定が無効です")
    if st["resolution"] not in ("orig", "2K", "4K", "8K") or st["api_resolution"] not in API_RESOLUTIONS:
        raise InvalidProject("解像度設定が無効です")
    if type(st["native_alpha"]) is not bool:
        raise InvalidProject("透過PNGの設定が無効です")
    if type(st["use_part_crops"]) is not bool:
        raise InvalidProject("パーツ別クロップの設定が無効です")
    if "updated_at" in st and not valid_number(st["updated_at"], 0, 253402300799):
        raise InvalidProject("更新日時が無効です")
    for key, default, low, high in (("ref8_angle_x", 45, 5, 55), ("ref8_angle_y", 30, 5, 40)):
        value = st.get(key, default)
        if type(value) is not int or not low <= value <= high or value % 5:
            raise InvalidProject("参照画像の角度設定が無効です")
    if (not valid_number(st.get("ref8_crop_scale", 0.72), 0.45, 1.0)
            or not valid_number(st.get("ref_expr_crop_scale", 1.0), 0.6, 1.5)):
        raise InvalidProject("参照画像の範囲設定が無効です")
    source_id = st.get("reference_source_id", "")
    if not isinstance(source_id, str) or (source_id and not re.fullmatch(r"[0-9a-f]{32}", source_id)):
        raise InvalidProject("参照画像の元画像設定が無効です")
    legacy = st["legacy_reference_settings"]
    legacy_keys = {f"{family}/{key}" for family, keys in REFERENCE_KEYS.items() for key in keys if key != "center"}
    if not isinstance(legacy, dict) or any(key not in legacy_keys or not isinstance(value, str) or len(value) > 512
                                          for key, value in legacy.items()):
        raise InvalidProject("参照画像の設定が無効です")

    source_size = None
    for path in staged.rglob("*.png"):
        with Image.open(path, formats=["PNG"]) as image:
            if image.width * image.height > MAX_PROJECT_PIXELS:
                raise InvalidProject("ZIP内の画像が大きすぎます")
            if path == staged / "source.png":
                source_size = image.size
            image.verify()
        with Image.open(path, formats=["PNG"]) as image:
            image.load()
    if st["source_exists"]:
        dimensions = (st["width"], st["height"])
        if any(type(n) is not int for n in dimensions) or source_size != dimensions:
            raise InvalidProject("元画像とプロジェクト設定の寸法が一致しません")
        if not (staged / "source_bg.png").is_file():
            for box in st["recommended_crops"].values():
                if compute_crop_box(box, *source_size)[2] ** 2 > MAX_PROJECT_PIXELS:
                    raise InvalidProject("クロップ画像が大きすぎます")
            build_bg_and_crops(st, staged)
    else:
        st["width"], st["height"] = 0, 0

    with (staged / "project.json").open("w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2, allow_nan=False)
    return st


def import_project_zip(archive):
    workspace = Path(PROJ_DIR)
    staging_root = Path(tempfile.mkdtemp(prefix=".l2d-import-", dir=workspace.parent))
    staged = staging_root / "project"
    backup = staging_root / "previous"
    installed = False
    try:
        staged.mkdir()
        for dirname in PROJECT_IMAGE_DIRS:
            (staged / dirname).mkdir()
        try:
            with zipfile.ZipFile(archive) as zf:
                entries = zf.infolist()
                if len(entries) > 4096 or sum(info.file_size for info in entries) > MAX_ZIP_EXPANDED_SIZE:
                    raise InvalidProject("ZIP展開後のサイズまたはファイル数が上限を超えています")
                seen = set()
                for info in entries:
                    name = info.orig_filename
                    if info.is_dir() and name in {d + "/" for d in PROJECT_IMAGE_DIRS}:
                        continue
                    mode = stat.S_IFMT(info.external_attr >> 16)
                    if (not project_zip_file(name) or name.casefold() in seen
                            or mode not in (0, stat.S_IFREG) or info.flag_bits & 1):
                        raise InvalidProject("ZIP内に対応していないファイルがあります")
                    seen.add(name.casefold())
                    limit = 4 * 1024**2 if name == "project.json" else 300 * 1024**2
                    if info.file_size > limit:
                        raise InvalidProject("ZIP内のファイルが大きすぎます")
                    with zf.open(info) as src, (staged / name).open("xb") as dst:
                        shutil.copyfileobj(src, dst)
            if "project.json" not in seen:
                raise InvalidProject("有効なプロジェクトZIPではありません (project.json が見つかりません)")
            st = validate_zip_project(staged)
        except InvalidProject:
            raise
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, Image.DecompressionBombError):
            raise InvalidProject("ZIP内のプロジェクト設定または画像を読み込めませんでした") from None

        workspace.rename(backup)
        try:
            staged.rename(workspace)
        except OSError:
            backup.rename(workspace)
            raise
        installed = True
        change_reference_workspace()
        reset_preview_cache()
        return st
    finally:
        # If moving the backup back also failed, keep it available for recovery.
        if installed or not backup.exists():
            shutil.rmtree(staging_root, ignore_errors=True)


def pil_to_b64_png(img: Image.Image) -> str:
    buf = BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def call_gemini_json(api_key: str, model: str, prompt: str, img: Image.Image, temperature: float = 0.2) -> dict:
    # Downscale large images to max 1024px for fast planner upload (original resolution untouched)
    plan_img = img.copy()
    plan_img.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    gen_cfg = {
        "temperature": temperature,
        "responseMimeType": "application/json",
    }
    model_id = model.lower()
    if model_id in ("gemini-4-neon", "gemini-4-hydrogen"):
        gen_cfg["maxOutputTokens"] = 65536
    if model_id.startswith(("gemini-3", "gemini-4")):
        gen_cfg["thinkingConfig"] = {"thinkingLevel": "LOW"}
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(plan_img)}},
            ]
        }],
        "generationConfig": gen_cfg,
    }
    print(f"[AI PLAN] Calling {model} (image={plan_img.size}) ...", flush=True)
    try:
        candidate = request_gemini(api_key, model, payload, timeout=90, attempts=1)
    except GeminiError as e:
        if "thinkingConfig" in gen_cfg and str(e).endswith("(HTTP 400)"):
            gen_cfg.pop("thinkingConfig", None)
            gen_cfg.pop("maxOutputTokens", None)
            candidate = request_gemini(api_key, model, payload, timeout=90, attempts=1)
        else:
            raise
    finish_reason = candidate.get("finishReason", "")
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if "text" in p).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3].strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        print(f"[AI PLAN] JSON parse failed (finishReason={finish_reason}, len={len(text)})", flush=True)
        hint = "（出力上限で途中切れ）" if finish_reason == "MAX_TOKENS" else ""
        raise GeminiError(f"Gemini APIから有効な設計データが返されませんでした{hint}") from None
    if not isinstance(parsed, dict):
        raise GeminiError("Gemini APIから有効な設計データが返されませんでした")
    return parsed


class GeminiError(RuntimeError):
    pass


class SafetyBlockError(GeminiError):
    pass


SAFETY_REASONS = {
    "SAFETY", "IMAGE_SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT",
    "IMAGE_PROHIBITED_CONTENT", "SPII", "RECITATION", "IMAGE_RECITATION",
    "MODEL_ARMOR",
}


def request_gemini(api_key, model, payload, timeout, attempts=1):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model):
        raise GeminiError("GeminiモデルIDの形式が無効です")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    for attempt in range(attempts):
        try:
            response = requests.post(
                url, headers={"x-goog-api-key": api_key}, json=payload,
                timeout=timeout, allow_redirects=False,
            )
        except requests.RequestException:
            error = "Gemini APIに接続できませんでした"
        else:
            try:
                data = response.json()
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            feedback = data.get("promptFeedback") or {}
            reason = feedback.get("blockReason")
            candidates = data.get("candidates") or []
            candidate = candidates[0] if candidates else {}
            finish_reason = candidate.get("finishReason")
            if reason and reason != "BLOCK_REASON_UNSPECIFIED":
                label = reason if reason in SAFETY_REASONS else "PROMPT_BLOCKED"
                raise SafetyBlockError(f"Geminiがリクエストをブロックしました ({label})")
            if finish_reason in SAFETY_REASONS:
                raise SafetyBlockError(f"Geminiが出力をブロックしました ({finish_reason})")

            status = response.status_code
            if status == 200:
                if not candidate:
                    raise GeminiError("Gemini APIから生成候補が返されませんでした")
                return candidate
            print(f"[GEMINI ERR] model={model} HTTP {status}", flush=True)
            error = f"Gemini APIリクエストに失敗しました (HTTP {status})"
            if status not in (429, 500, 502, 503, 504):
                raise GeminiError(error)
        if attempt + 1 < attempts:
            time.sleep(4 * (attempt + 1))
    raise GeminiError(error)


GEMINI_HOST = "generativelanguage.googleapis.com"


def upload_batch_reference(api_key, reference):
    png = base64.b64decode(reference)
    headers = {
        "x-goog-api-key": api_key,
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(len(png)),
        "X-Goog-Upload-Header-Content-Type": "image/png",
    }
    try:
        session = requests.post(
            f"https://{GEMINI_HOST}/upload/v1beta/files",
            headers=headers, json={"file": {"display_name": "Live2D batch reference"}},
            timeout=20, allow_redirects=False,
        )
        if session.status_code == 429:
            raise GeminiError("Gemini Files APIの送信上限に達しました (HTTP 429)")
        upload_url = session.headers.get("X-Goog-Upload-URL", "")
        parsed = urlparse(upload_url)
        if (
            not 200 <= session.status_code < 300
            or parsed.scheme != "https" or parsed.netloc != GEMINI_HOST
            or not parsed.path.startswith("/upload/")
        ):
            return None, None
        uploaded = requests.post(
            upload_url, data=png, timeout=60, allow_redirects=False,
            headers={"X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize"},
        )
        if uploaded.status_code == 429:
            raise GeminiError("Gemini Files APIの送信上限に達しました (HTTP 429)")
        if not 200 <= uploaded.status_code < 300:
            return None, None
        file = uploaded.json().get("file") or {}
        name, uri = file.get("name", ""), file.get("uri", "")
        if not isinstance(name, str) or not re.fullmatch(r"files/[A-Za-z0-9_-]+", name):
            return None, None
        if uri != f"https://{GEMINI_HOST}/v1beta/{name}" or file.get("state") not in (None, "ACTIVE"):
            return name, None
        return name, uri
    except (requests.RequestException, ValueError, AttributeError):
        return None, None


def delete_batch_reference(api_key, name):
    try:
        response = requests.delete(
            f"https://{GEMINI_HOST}/v1beta/{name}",
            headers={"x-goog-api-key": api_key}, timeout=5, allow_redirects=False,
        )
        return 200 <= response.status_code < 300 or response.status_code == 404
    except requests.RequestException:
        return False


def call_transparent_image(api_key, model, prompt, image, aspect, resolution, file_uri,
                           context_reference=None, context_uri=None):
    if model != "gemini-nano-banana-3":
        raise GeminiError("透過PNG生成には Nano Banana 3 を選択してください")
    reference = {"type": "image", "mime_type": "image/png"}
    if file_uri:
        reference["uri"] = file_uri
    else:
        reference["data"] = image if isinstance(image, str) else pil_to_b64_png(image)
    inputs = [reference]
    if context_reference:
        context = {"type": "image", "mime_type": "image/png"}
        if context_uri:
            context["uri"] = context_uri
        else:
            context["data"] = context_reference
        inputs.append(context)
        prompt = (
            "The FIRST image is the exact output canvas and the only source for scale and placement. "
            "The SECOND image is the entire same character for identity, viewer's left/right, "
            "and surrounding anatomy only. Preserve the framing of the first cropped image. "
            "Do not use the full character framing or move/rescale the part.\n\n" + prompt
        )
    inputs.append({"type": "text", "text": prompt})
    response_format = {
        "type": "image", "background": "transparent", "mime_type": "image/png", "aspect_ratio": aspect,
    }
    if resolution in ("1K", "2K", "4K", "8K"):
        response_format["image_size"] = resolution
    try:
        response = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"x-goog-api-key": api_key, "Api-Revision": "2026-05-20"},
            json={
                "model": model, "input": inputs,
                "response_format": response_format, "store": False,
            },
            timeout=300, allow_redirects=False,
        )
    except requests.RequestException:
        raise GeminiError("Gemini APIに接続できませんでした") from None

    if response.status_code != 200:
        raise GeminiError(f"Gemini APIリクエストに失敗しました (HTTP {response.status_code})")
    try:
        interaction = response.json()
    except ValueError:
        raise GeminiError("Gemini APIの応答を読み込めませんでした") from None
    if not isinstance(interaction, dict) or interaction.get("status") != "completed":
        raise GeminiError("Geminiの透過画像生成が完了しませんでした")
    for step in interaction.get("steps") or []:
        if step.get("type") == "model_output":
            for item in step.get("content") or []:
                if item.get("type") == "image" and item.get("data"):
                    try:
                        return Image.open(BytesIO(base64.b64decode(item["data"])), formats=["PNG"])
                    except (OSError, ValueError):
                        raise GeminiError("Gemini APIから返されたPNGを読み込めませんでした") from None
    raise GeminiError("Gemini APIから透過画像が返されませんでした")


def call_gemini_image(api_key: str, model: str, prompt: str, img: Image.Image | str, aspect: str,
                      resolution: str = "orig", temperature: float = 0.25,
                      *, attempts=3, decode=True, transparent=False, file_uri=None,
                      context_reference=None, context_uri=None) -> Image.Image:
    if transparent:
        return call_transparent_image(
            api_key, model, prompt, img, aspect, resolution, file_uri, context_reference, context_uri,
        )

    img_cfg = {"aspectRatio": aspect}
    # Select a supported API size before sending the request. PSD size is set separately.
    if model == "gemini-2.5-flash-image":
        resolution = "orig"
    elif resolution == "8K" and model in ("gemini-nano-banana-2.1", "gemini-3.1-flash-image", "gemini-3-pro-image"):
        resolution = "4K"
    if resolution in ("1K", "2K", "4K", "8K"):
        img_cfg["imageSize"] = resolution

    reference = (
        {"fileData": {"mimeType": "image/png", "fileUri": file_uri}} if file_uri else
        {"inline_data": {"mime_type": "image/png", "data": img if isinstance(img, str) else pil_to_b64_png(img)}}
    )
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                reference,
            ]
        }],
        "generationConfig": {
            "temperature": temperature,
            "responseModalities": ["IMAGE"],
            "imageConfig": img_cfg,
        },
    }

    candidate = request_gemini(api_key, model, payload, timeout=240, attempts=attempts)
    if candidate.get("finishReason") in (None, "STOP", "MAX_TOKENS"):
        for part in (candidate.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data") or {}
            if inline.get("data"):
                try:
                    image = Image.open(BytesIO(base64.b64decode(inline["data"])))
                    if not decode:
                        return image
                    with image:
                        return image.convert("RGB")
                except (OSError, ValueError):
                    raise GeminiError("Gemini APIから返された画像を読み込めませんでした") from None
    raise GeminiError("Gemini APIから画像が返されませんでした")


def decode_data_url(data_url: str) -> bytes:
    if "," in data_url:
        data_url = data_url.split(",", 1)[1]
    return base64.b64decode(data_url)


# Latest preview pixels per layer, keyed by file version, canvas size and transform.
PREVIEW_CACHE = {}
PREVIEW_FRAME = None
PREVIEW_MAX_H = 960


def reset_preview_cache():
    global PREVIEW_FRAME
    PREVIEW_CACHE.clear()
    PREVIEW_FRAME = None


def load_layer_items_bottom_to_top(st, target_w=None, target_h=None, use_preview_cache=False):
    return list(iter_layer_items_bottom_to_top(st, target_w, target_h, use_preview_cache))


def iter_layer_items_bottom_to_top(st, target_w=None, target_h=None, use_preview_cache=False, parts_dir=None):
    w = target_w or st["width"]
    h = target_h or st["height"]
    sx = w / max(1, st["width"])
    sy = h / max(1, st["height"])
    parts_dir = PARTS_OUT_DIR if parts_dir is None else parts_dir
    resample = Image.Resampling.BILINEAR if use_preview_cache else Image.Resampling.LANCZOS
    if use_preview_cache:
        for removed_id in PREVIEW_CACHE.keys() - {layer["id"] for layer in st["layers"]}:
            PREVIEW_CACHE.pop(removed_id)
    for layer in reversed(st["layers"]):
        if use_preview_cache and not bool(layer.get("visible", True)):
            continue
        lid = layer["id"]
        path = os.path.join(parts_dir, f"{lid}.png")
        rgba = None
        bounds = None
        cache_key = None
        try:
            info = os.stat(path)
        except FileNotFoundError:
            if use_preview_cache:
                PREVIEW_CACHE.pop(lid, None)
        else:
            ox = int(round(float(layer.get("offset_x", 0)) * sx))
            oy = int(round(float(layer.get("offset_y", 0)) * sy))
            sc = float(layer.get("scale", 1.0))
            source_key = (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size, w, h)
            cache_key = (*source_key, ox, oy, sc)
            cached = PREVIEW_CACHE.get(lid) if use_preview_cache else None
            if cached is not None and cached[0] == cache_key:
                _, rgba, bounds = cached
            else:
                if use_preview_cache:
                    img = load_preview_pixels(path, lid, source_key, (w, h))
                    img = transform_layer_canvas(img, ox, oy, sc, resample)
                    bounds = img.getchannel("A").getbbox()
                    rgba = np.asarray(img.crop(bounds)) if bounds else None
                    PREVIEW_CACHE[lid] = (cache_key, rgba, bounds)
                else:
                    img = load_layer_canvas(path, (w, h), ox, oy, sc, resample)
                    rgba = np.asarray(img)
        yield {
            "id": lid,
            "name": layer["name_jp"],
            "rgba": rgba,
            "bounds": bounds,
            "version": cache_key,
            "blend_mode": layer.get("blend_mode", "normal"),
            "opacity": int(layer.get("opacity", 255)),
            "visible": bool(layer.get("visible", True)),
        }


def load_preview_pixels(path, lid, source_key, size):
    cache = Path(THUMBS_OUT_DIR) / "preview" / f"{lid}.png"
    signature = ":".join(map(str, source_key))
    try:
        with Image.open(cache) as saved:
            if saved.size == size and saved.info.get("layer_version") == signature:
                return saved.convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        pass

    img = load_layer_canvas(path, size, 0, 0, 1.0, Image.Resampling.BILINEAR)
    temp = cache.with_name(f".{lid}.{uuid4().hex}.tmp")
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        info = PngInfo()
        info.add_text("layer_version", signature)
        img.save(temp, format="PNG", pnginfo=info, compress_level=1)
        temp.replace(cache)
    except OSError:
        pass
    finally:
        with suppress(OSError):
            temp.unlink(missing_ok=True)
    return img


def add_temple_parts(st, body):
    from temple_parts import face_bounds, backing_lock, place_profile_lock
    if not isinstance(body, dict):
        raise InvalidProject("リクエスト形式が無効です")
    if body.get("revision") != REFERENCE_WORKSPACE:
        raise InvalidProject("元画像が変わりました。側面画を読み込み直してください")
    validate_layers(st["layers"])
    layers = {l["id"]: l for l in st["layers"]}
    ids = [body.get(k) for k in ("face", "left", "right")]
    profile = body.get("mode") == "profile"
    if profile:
        if not valid_image_id(ids[0]) or ids[0] not in layers:
            raise InvalidProject("顔ベースを選択してください")
    elif not all(valid_image_id(i) and i in layers for i in ids) or ids[0] in ids[1:]:
        raise InvalidProject("顔と横髪のレイヤーを選択してください")
    if body.get("project_id") != st.get("project_id"):
        raise InvalidProject("プロジェクトが変わりました。再度選択してください")
    width = body.get("width", 22)
    if type(width) is not int or not 10 <= width <= 35:
        raise InvalidProject("幅は顔幅の10〜35%にしてください")
    def source(i):
        layer = layers[i]
        path = Path(PARTS_OUT_DIR) / (i + ".png")
        if not path.is_file():
            raise InvalidProject("画像がありません: " + layer["name_jp"])
        return load_layer_canvas(path, (st["width"], st["height"]),
            round(layer.get("offset_x", 0)), round(layer.get("offset_y", 0)),
            layer.get("scale", 1), Image.Resampling.LANCZOS)

    tag = uuid4().hex[:10]
    parts = []
    for side, label in (("left","左"), ("right","右")):
        parts.append(dict(id=f"temple_fill_{side}_{tag}", name_jp=f"側頭部・回り込み補助（画面{label}）",
            crop_source="head_crop", blend_mode="normal", visible=False, opacity=255,
            part_task=f"Only the hidden temple hair above the ear on the viewer's {side}.",
            inpaint_instruction="Keep the ear and skin out of the hair texture.", has_image=True))
    index = list(layers).index(ids[0])
    new = dict(st, layers=st["layers"][:index]+parts+st["layers"][index:])
    validate_layers(new["layers"])
    created = []
    try:
        bounds = face_bounds(source(ids[0]))
        for part, i, side in zip(parts, ids[1:], ("left", "right")):
            if profile:
                result = place_profile_lock(i, (st["width"], st["height"]), bounds, side, width)
            else:
                result = backing_lock(source(i), bounds, side, width)
            path = Path(PARTS_OUT_DIR) / (part["id"]+".png")
            with path.open("xb") as f:
                created.append(path)
                result.save(f, format="PNG", compress_level=1)
            del result
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=PROJ_DIR, delete=False) as f:
            created.append(Path(f.name))
            json.dump(new, f, ensure_ascii=False, indent=2)
        os.replace(f.name, STATE_PATH)
    except Exception as exc:
        for path in created:
            path.unlink(missing_ok=True)
        if isinstance(exc, ValueError):
            raise InvalidProject(str(exc)) from exc
        raise
    return [p["id"] for p in parts]



def load_layer_canvas(path, size, offset_x, offset_y, scale, resample):
    with Image.open(path) as source:
        img = source if source.mode == "RGBA" else source.convert("RGBA")
        if img.size != size:
            img = img.resize(size, resample)
        elif img is source:
            img = img.copy()
    return transform_layer_canvas(img, offset_x, offset_y, scale, resample)


def transform_layer_canvas(img, offset_x, offset_y, scale, resample):
    if offset_x == 0 and offset_y == 0 and abs(scale - 1.0) <= 1e-3:
        return img

    ys, xs = np.where(np.asarray(img.getchannel("A")) > 5)
    if not len(xs):
        return img
    canvas = Image.new("RGBA", img.size)
    if abs(scale - 1.0) > 1e-3:
        w, h = img.size
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), resample)
        cx, cy = float(xs.mean()), float(ys.mean())
        offset_x = round(cx - cx * scale + offset_x)
        offset_y = round(cy - cy * scale + offset_y)
    canvas.paste(img, (offset_x, offset_y))
    return canvas


def render_preview(st):
    global PREVIEW_FRAME
    w, h = st["width"], st["height"]
    scale = min(1.0, PREVIEW_MAX_H / max(1, h))
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    items = load_layer_items_bottom_to_top(st, *size, use_preview_cache=True)
    current = {
        item["id"]: (item["version"], item["blend_mode"], item["opacity"], item["bounds"])
        for item in items if item["bounds"] is not None
    }

    frame = None
    if PREVIEW_FRAME and PREVIEW_FRAME[0].size == size:
        previous_frame, previous = PREVIEW_FRAME
        # Reordering any layers that stayed visible can change their blend results.
        if [lid for lid in previous if lid in current] == [lid for lid in current if lid in previous]:
            changed = [
                entry[-1]
                for group, other in ((previous, current), (current, previous))
                for lid, entry in group.items() if entry != other.get(lid)
            ]
            if not changed:
                return previous_frame
            left = min(b[0] for b in changed)
            top = min(b[1] for b in changed)
            right = max(b[2] for b in changed)
            bottom = max(b[3] for b in changed)
            region = []
            for item in items:
                if item["bounds"] is None:
                    continue
                x0, y0, x1, y1 = item["bounds"]
                a, b = max(x0, left), max(y0, top)
                c, d = min(x1, right), min(y1, bottom)
                if a < c and b < d:
                    region.append({
                        **item,
                        "rgba": item["rgba"][b-y0:d-y0, a-x0:c-x0],
                        "bounds": (a-left, b-top, c-left, d-top),
                    })
            patch = composite_layers_rgba(region, right-left, bottom-top)
            frame = previous_frame.copy()
            frame.paste(patch, (left, top))
    if frame is None:
        frame = composite_layers_rgba(items, *size)
    PREVIEW_FRAME = (frame, current)
    return frame


def make_local_crop(box, source=None):
    x, y, side = box
    if source is not None:
        return source.crop((x, y, x + side, y + side))
    with Image.open(os.path.join(PROJ_DIR, "source.png")) as image:
        return make_local_crop(box, image).convert("RGBA")


def prepare_part_reference(st, layer, resolution, smart_res, references, transparent=False, api_resolution="auto",
                           local_box=None):
    bg_hex = st.get("chroma_key_hex", "#00FF00")
    blend = layer.get("blend_mode", "normal")
    tw, th = get_target_canvas_size(st, resolution)
    crop_key = layer.get("crop_source", "full_body")
    crop_settings = st.get("recommended_crops", {}).get(crop_key)
    parent_id = layer.get("source_part_id")
    parent_path = os.path.join(PARTS_OUT_DIR, f"{parent_id}.png")

    frame = None
    if local_box:
        x, y, side = local_box
        # Scale the actual input crop into the PSD canvas, including its margin.
        sw, sh = st["width"], st["height"]
        box = (round(x * tw / sw), round(y * th / sh), max(1, round(side * max(tw / sw, th / sh))))
        # Most local references are unique. Encode these per request rather than retaining all of them.
        if "local_crop_source" not in references:
            with Image.open(os.path.join(PROJ_DIR, "source.png")) as source:
                references["local_crop_source"] = source.convert("RGBA")
        with make_local_crop(local_box, references["local_crop_source"]) as part_crop:
            reference = pil_to_b64_png(part_crop)
        aspect = "1:1"
    elif parent_id and os.path.isfile(parent_path):
        cache_key = ("parent_part", parent_id, transparent, tw, th)
        if cache_key not in references:
            ref_img, box = make_part_square_ref(parent_path, tw, th, bg_hex, transparent=transparent)
            references[cache_key] = (pil_to_b64_png(ref_img), box)
        reference, box = references[cache_key]
        aspect = "1:1"
    else:
        cache_key = (crop_key if crop_settings else "full_body", transparent)
        if cache_key not in references:
            if transparent:
                with Image.open(os.path.join(PROJ_DIR, "source.png")) as source:
                    full_bg = source.convert("RGBA")
            else:
                full_bg = load_chroma_background(PROJ_DIR, bg_hex)
            if crop_settings:
                ref_box = compute_crop_box(crop_settings, *full_bg.size)
                if transparent:
                    x, y, side = ref_box
                    full_bg = full_bg.crop((x, y, x + side, y + side))
                else:
                    full_bg = crop_reference(full_bg, ref_box, bg_hex)
                reference_aspect, reference_frame = "1:1", None
            else:
                fill = (0, 0, 0, 0) if transparent else hex_to_rgb(bg_hex)
                full_bg, reference_aspect, reference_frame = pad_to_model_aspect(full_bg, fill)
            references[cache_key] = (pil_to_b64_png(full_bg), reference_aspect, reference_frame)
        reference, aspect, frame = references[cache_key]
        box = compute_crop_box(crop_settings, tw, th) if crop_settings else None

    task = layer.get("part_task", "")
    lid_low = (layer.get("id") or "").lower()
    jp_low = (layer.get("name_jp") or "").lower()
    is_rear_hair = (
        blend == "normal"
        and "twintail" not in lid_low and "ツインテ" not in jp_low
        and "ribbon" not in lid_low and "リボン" not in jp_low
        and (layer["id"] == BACK_HAIR_PRESET_ID or "hair_back" in lid_low or "後ろ髪" in jp_low or "後頭部" in jp_low)
    )
    if is_rear_hair:
        background = "transparent pixels" if transparent else f"flat solid {bg_hex}"
        prompt = TEMPLATE_REAR_HAIR.format(task=task, inpaint=layer.get("inpaint_instruction", ""), background=background)
    elif transparent:
        prompt = TEMPLATE_TRANSPARENT.format(task=task, inpaint=layer.get("inpaint_instruction", ""))
    elif blend == "multiply":
        prompt = TEMPLATE_MULTIPLY.format(task=task)
    elif blend in ("add", "screen"):
        prompt = TEMPLATE_ADD.format(task=task)
    else:
        prompt = TEMPLATE_NORMAL.format(task=task, bg_hex=bg_hex, inpaint=layer.get("inpaint_instruction", ""))
    target_long = box[2] if smart_res and box else max(tw, th)
    api_size = choose_api_image_size(target_long, api_resolution, blend if smart_res else "normal")
    return reference, prompt, aspect, api_size, box, tw, th, blend, bg_hex, frame


def generate_layer_image(st, layer, body, batch=None):
    resolution = body.get("resolution") or st.get("resolution", "orig")
    smart_res = body.get("smart_res", st.get("smart_res", True))
    use_part_crops = body.get("use_part_crops", st.get("use_part_crops", True))
    api_resolution = layer.get("api_resolution", "inherit")
    if api_resolution == "inherit":
        api_resolution = body.get("api_resolution", st.get("api_resolution", "auto"))
    if api_resolution not in API_RESOLUTIONS:
        raise InvalidProject("API生成サイズが無効です")
    model = body.get("image_model") or "gemini-nano-banana-3"
    transparent = (
        model == "gemini-nano-banana-3" and layer.get("blend_mode", "normal") == "normal"
        and body.get("native_alpha", st.get("native_alpha", True))
    )
    with PROJECT_LOCK:
        if batch and batch.stop_event.is_set():
            return None
        local_box = active_part_crop(st, layer) if transparent and use_part_crops else None
        references = batch.references if batch else {}
        reference, prompt, aspect, api_size, box, tw, th, blend, bg_hex, frame = prepare_part_reference(
            st, layer, resolution, smart_res, references, transparent, api_resolution, local_box,
        )
        context_reference = None
        if local_box and layer["part_crop_mode"] == "context":
            if "part_crop_context" not in references:
                with references["local_crop_source"].copy() as context:
                    context.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                    references["part_crop_context"] = pil_to_b64_png(context)
            context_reference = references["part_crop_context"]
        if local_box and not batch:
            references.pop("local_crop_source").close()
    file_uri = None
    context_uri = None
    if batch:
        if context_reference:
            context_uri = batch.reference_uri(body["api_key"], context_reference, None, transparent)
        elif not local_box and model == "gemini-nano-banana-3" and not layer.get("source_part_id"):
            file_uri = batch.reference_uri(body["api_key"], reference, layer.get("crop_source", "full_body"), transparent)
        if not acquire_batch_send_slot(batch.stop_event, batch.requests_per_minute):
            return None
    image = call_gemini_image(
        body["api_key"], model, prompt, reference, aspect, api_size,
        float(body.get("temperature", 0.25)), attempts=1 if batch else 3, decode=False,
        transparent=transparent, file_uri=file_uri, context_reference=context_reference, context_uri=context_uri,
    )
    lid = layer["id"]
    with image, PROJECT_LOCK:
        with image.convert("RGBA" if transparent else "RGB") as pixels:
            if transparent:
                alpha_min, alpha_max = pixels.getchannel("A").getextrema()
                if alpha_min == 255 or alpha_max == 0:
                    raise GeminiError("Geminiから有効な透過レイヤーが返されませんでした")
            output = process_generated_to_canvas(
                pixels, tw, th, box, blend, bg_hex, preserve_alpha=transparent, frame=frame,
            )
            with output, tempfile.TemporaryDirectory(prefix=".generate-", dir=PROJ_DIR) as scratch:
                raw = Path(scratch) / "raw.png"
                part = Path(scratch) / "part.png"
                pixels.save(raw)
                output.save(part)
                raw.replace(Path(RAW_OUT_DIR) / f"{lid}.png")
                part.replace(Path(PARTS_OUT_DIR) / f"{lid}.png")
    return {"ok": True, "id": lid, "size": [tw, th], "api_size": api_size,
            "part_crop_mode": layer["part_crop_mode"] if local_box else "off"}


def batch_send_delay(now, limit):
    while BATCH_SEND_TIMES and now - BATCH_SEND_TIMES[0] >= 60:
        BATCH_SEND_TIMES.popleft()
    index = len(BATCH_SEND_TIMES) - limit
    return 60 - (now - BATCH_SEND_TIMES[index]) if index >= 0 else 0


def acquire_batch_send_slot(stop_event, limit):
    while not stop_event.is_set():
        with BATCH_RATE_LOCK:
            if stop_event.is_set():
                return False
            now = time.monotonic()
            delay = batch_send_delay(now, limit)
            if delay == 0:
                BATCH_SEND_TIMES.append(now)
                return True
        stop_event.wait(delay)
    return False


class GenerationBatch:
    def __init__(self, total, parallel, scoped=False):
        self.id = uuid4().hex
        self.total = total
        self.parallel = min(total, parallel)
        self.scoped = scoped
        self.requests_per_minute = max(BASE_BATCH_REQUESTS_PER_MINUTE, parallel)
        self.completed = []
        self.active = 0
        self.running = True
        self.stop_event = threading.Event()
        self.error = None
        self.references = {}
        self.reference_files = {}
        self.reference_counts = {}
        self.upload_lock = threading.Lock()

    def reference_uri(self, api_key, reference, crop_key, transparent):
        if self.reference_counts.get((crop_key, transparent), 0) < 2:
            return None
        with self.upload_lock:
            if self.stop_event.is_set():
                return None
            if reference not in self.reference_files:
                try:
                    self.reference_files[reference] = upload_batch_reference(api_key, reference)
                except GeminiError:
                    self.stop_event.set()
                    raise
            return self.reference_files[reference][1]

    def snapshot(self):
        with BATCH_RATE_LOCK:
            next_send_in = (
                math.ceil(batch_send_delay(time.monotonic(), self.requests_per_minute)) if self.running else 0
            )
        return {
            "id": self.id, "total": self.total, "parallel": self.parallel, "completed": list(self.completed),
            "active": self.active, "running": self.running, "stopping": self.stop_event.is_set(),
            "error": self.error, "next_send_in": next_send_in, "scoped": self.scoped,
        }

    def run(self, st, layers, body):
        uses_alpha = body.get("native_alpha", st.get("native_alpha", True))
        nano_banana_3 = (body.get("image_model") or "gemini-nano-banana-3") == "gemini-nano-banana-3"
        use_part_crops = body.get("use_part_crops", st.get("use_part_crops", True))
        for layer in layers:
            if not layer.get("source_part_id"):
                transparent = bool(uses_alpha and layer.get("blend_mode", "normal") == "normal")
                if transparent and nano_banana_3 and use_part_crops and active_part_crop(st, layer):
                    if layer["part_crop_mode"] != "context":
                        continue
                    key = (None, True)
                else:
                    key = (layer.get("crop_source", "full_body"), transparent)
                self.reference_counts[key] = self.reference_counts.get(key, 0) + 1
        pending = iter(layers)

        def worker():
            while True:
                with PROJECT_LOCK:
                    if self.stop_event.is_set():
                        return
                    layer = next(pending, None)
                    if layer is None:
                        return
                    self.active += 1
                try:
                    result = generate_layer_image(st, layer, body, self)
                    if result:
                        with PROJECT_LOCK:
                            self.completed.append(layer["id"])
                except Exception as exc:
                    self.stop_event.set()
                    with PROJECT_LOCK:
                        if self.error is None:
                            reason = str(exc) if isinstance(exc, GeminiError) else "画像の生成または保存に失敗しました"
                            self.error = f'{layer["name_jp"]} — {reason}'
                finally:
                    with PROJECT_LOCK:
                        self.active -= 1

        try:
            with ThreadPoolExecutor(max_workers=self.parallel) as pool:
                for _ in range(self.parallel):
                    pool.submit(worker)
        except RuntimeError:
            with PROJECT_LOCK:
                if self.error is None:
                    self.error = "一括生成の処理を開始できませんでした"
                self.stop_event.set()
        finally:
            for name, _ in self.reference_files.values():
                if name and not delete_batch_reference(body["api_key"], name):
                    print("Gemini Files APIの一時ファイルを削除できませんでした。サービス側の自動削除を待ちます。", flush=True)
            with PROJECT_LOCK:
                self.reference_files.clear()
                local_source = self.references.pop("local_crop_source", None)
                if local_source is not None:
                    local_source.close()
                self.references.clear()
                self.running = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Keep console clean

    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_binary_headers(self, length, content_type, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        if filename:
            ascii_name = re.sub(r"[^\x20-\x7e]+", "_", filename).replace('"', "_")
            if not ascii_name.strip("_."):
                ascii_name = "download"
            encoded = quote(filename, safe="")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}',
            )
        self.end_headers()

    def send_bytes(self, data: bytes, content_type: str, filename: str = None):
        self.send_binary_headers(len(data), content_type, filename)
        self.wfile.write(data)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def allow_local_request(self):
        port = self.server.server_port
        host = self.headers.get("Host", "").lower()
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            allowed_hosts.update(("127.0.0.1", "localhost"))
        origin = self.headers.get("Origin")
        if (host in allowed_hosts and origin in (None, f"http://{host}")
                and self.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site")):
            return True
        self.send_json({"ok": False, "error": "ローカルGUIからアクセスしてください"}, 403)
        return False

    def do_GET(self):
        if self.allow_local_request():
            with PROJECT_LOCK:
                self.handle_get()

    def handle_get(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            with open(os.path.join(GUI_DIR, "index.html"), "rb") as f:
                self.send_bytes(f.read(), "text/html; charset=utf-8")
            return

        if path == "/api/batch/status":
            self.send_json({"batch": CURRENT_BATCH.snapshot() if CURRENT_BATCH else None})
            return

        if path == "/api/state":
            st = load_state()
            st["temple_revision"] = REFERENCE_WORKSPACE
            for l in st["layers"]:
                l["has_image"] = os.path.exists(os.path.join(PARTS_OUT_DIR, f"{l['id']}.png"))
            st["genai_installed"] = True  # Direct REST API via requests (no google-genai SDK required)
            st["has_workspace_parts"] = os.path.exists(os.path.join(BASE_DIR, "parts")) and len(
                [x for x in os.listdir(os.path.join(BASE_DIR, "parts")) if x.endswith(".png")]
            ) > 0
            st["has_orig_backup"] = os.path.exists(os.path.join(PROJ_DIR, "source_orig.png"))
            self.send_json(st)
            return

        if path == "/api/projects":
            st = load_state()
            self.send_json({
                "ok": True,
                "current_project_id": st.get("project_id", ""),
                "current_project_name": st.get("project_name", ""),
                "projects": list_saved_projects(),
            })
            return

        if path == "/api/planner_prompt":
            self.send_json({"ok": True, "prompt": PLANNER_PROMPT})
            return

        if path == "/api/ref_8dir/state":
            st = load_state()
            if (st.get("source_exists") and os.path.isfile(os.path.join(PROJ_DIR, "source.png"))
                    and not active_reference_path(st, "ref_8dir", "center")):
                build_head_decollete_ref(st)
            self.send_json({
                "ok": True,
                "source_exists": bool(st.get("source_exists")),
                "center_exists": bool(active_reference_path(st, "ref_8dir", "center")),
                "workspace_revision": REFERENCE_WORKSPACE,
                "angle_x": int(st.get("ref8_angle_x", 45)),
                "angle_y": int(st.get("ref8_angle_y", 30)),
                "crop_scale": int(round(float(st.get("ref8_crop_scale", 0.72)) * 100)),
                "dirs": {key: bool(active_reference_path(st, "ref_8dir", key)) for key in REF8_DIR_MAP},
            })
            return

        if path == "/api/ref_8dir/image":
            qs = parse_qs(parsed.query)
            dkey = qs.get("dir", [""])[0]
            allowed = REFERENCE_KEYS["ref_8dir"] | {"sheet"}
            if dkey not in allowed:
                self.send_response(400)
                self.end_headers()
                return
            st = load_state()
            fpath = (build_ref8_sheet(st, st.get("ref8_angle_x", 45), st.get("ref8_angle_y", 30))
                     if dkey == "sheet" and st.get("source_exists") else active_reference_path(st, "ref_8dir", dkey))
            if not fpath:
                self.send_response(404)
                self.end_headers()
                return
            with open(fpath, "rb") as f:
                self.send_bytes(f.read(), "image/png")
            return

        if path == "/api/ref_8dir/export_sheet":
            st = load_state()
            if not st.get("source_exists"):
                self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                return
            ax = int(st.get("ref8_angle_x", 45))
            ay = int(st.get("ref8_angle_y", 30))
            sheet_path = build_ref8_sheet(st, ax, ay)
            base_name = sanitize_project_id(st["project_name"]) if st.get("project_name") else "live2d"
            with open(sheet_path, "rb") as f:
                self.send_bytes(f.read(), "image/png", filename=f"{base_name}_head_8dir_X{ax}_Y{ay}.png")
            return

        if path == "/api/ref_8dir/orbit_gif":
            st = load_state()
            if not st.get("source_exists"):
                self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                return
            qs = parse_qs(parsed.query)
            show_guides = qs.get("guides", ["1"])[0] != "0"
            download = qs.get("download", ["0"])[0] == "1"
            ax = int(st.get("ref8_angle_x", 45))
            ay = int(st.get("ref8_angle_y", 30))
            gif_path = build_ref8_orbit_gif(st, ax, ay, size=512, show_guides=show_guides)
            base_name = sanitize_project_id(st["project_name"]) if st.get("project_name") else "live2d"
            fname = f"{base_name}_head_8dir_orbit_X{ax}_Y{ay}.gif" if download else None
            with open(gif_path, "rb") as f:
                self.send_bytes(f.read(), "image/gif", filename=fname)
            return

        if path == "/api/ref_8dir/export_zip":
            st = load_state()
            if not st.get("source_exists"):
                self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                return
            ax = int(st.get("ref8_angle_x", 45))
            ay = int(st.get("ref8_angle_y", 30))
            sheet_path = build_ref8_sheet(st, ax, ay)
            buf = BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
                if os.path.isfile(sheet_path):
                    zf.write(sheet_path, "sheet_3x3.png")
                for key in ["center", *[d[0] for d in REF8_DIRECTIONS]]:
                    fp = active_reference_path(st, "ref_8dir", key)
                    if fp:
                        zf.write(fp, f"{key}.png")
            base_name = sanitize_project_id(st["project_name"]) if st.get("project_name") else "live2d"
            self.send_bytes(buf.getvalue(), "application/zip", filename=f"{base_name}_head_8dir_X{ax}_Y{ay}.zip")
            return

        if path == "/api/ref_expr/state":
            st = load_state()
            if (st.get("source_exists") and os.path.isfile(os.path.join(PROJ_DIR, "source.png"))
                    and not active_reference_path(st, "ref_expr", "center")):
                build_face_expr_ref(st)
            self.send_json({
                "ok": True,
                "source_exists": bool(st.get("source_exists")),
                "center_exists": bool(active_reference_path(st, "ref_expr", "center")),
                "workspace_revision": REFERENCE_WORKSPACE,
                "crop_scale": int(round(float(st.get("ref_expr_crop_scale", 1.0)) * 100)),
                "exprs": {key: bool(active_reference_path(st, "ref_expr", key)) for key in REF_EXPR_MAP},
            })
            return

        if path == "/api/ref_expr/image":
            qs = parse_qs(parsed.query)
            ekey = qs.get("expr", [""])[0]
            allowed = REFERENCE_KEYS["ref_expr"] | {"sheet"}
            if ekey not in allowed:
                self.send_response(400)
                self.end_headers()
                return
            st = load_state()
            fpath = (build_ref_expr_sheet(st) if ekey == "sheet" and st.get("source_exists")
                     else active_reference_path(st, "ref_expr", ekey))
            if not fpath:
                self.send_response(404)
                self.end_headers()
                return
            with open(fpath, "rb") as f:
                self.send_bytes(f.read(), "image/png")
            return

        if path == "/api/ref_expr/export_sheet":
            st = load_state()
            if not st.get("source_exists"):
                self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                return
            sheet_path = build_ref_expr_sheet(st)
            base_name = sanitize_project_id(st["project_name"]) if st.get("project_name") else "live2d"
            with open(sheet_path, "rb") as f:
                self.send_bytes(f.read(), "image/png", filename=f"{base_name}_expressions_sheet.png")
            return

        if path == "/api/ref_expr/export_zip":
            st = load_state()
            if not st.get("source_exists"):
                self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                return
            sheet_path = build_ref_expr_sheet(st)
            buf = BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
                if os.path.isfile(sheet_path):
                    zf.write(sheet_path, "sheet_expr.png")
                for key in ["center", *[e[0] for e in REF_EXPRESSIONS]]:
                    fp = active_reference_path(st, "ref_expr", key)
                    if fp:
                        zf.write(fp, f"{key}.png")
            base_name = sanitize_project_id(st["project_name"]) if st.get("project_name") else "live2d"
            self.send_bytes(buf.getvalue(), "application/zip", filename=f"{base_name}_expressions.zip")
            return

        if path == "/api/project_thumb":
            qs = parse_qs(parsed.query)
            pid = qs.get("id", [""])[0]
            try:
                pdir = safe_project_dir(pid)
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return
            tpath = os.path.join(pdir, "thumb_source.png")
            if not os.path.exists(tpath):
                generate_project_thumb(pdir)
            if not os.path.exists(tpath):
                self.send_response(404)
                self.end_headers()
                return
            with open(tpath, "rb") as f:
                self.send_bytes(f.read(), "image/png")
            return

        if path == "/api/project/export_zip":
            st = load_state()
            proj_name = st.get("project_name") or "live2d_project"
            safe_name = sanitize_project_id(proj_name)
            buf = BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
                zf.writestr("project.json", json.dumps(st, ensure_ascii=False))
                for root, dirs, files in os.walk(PROJ_DIR):
                    rel_root = os.path.relpath(root, PROJ_DIR)
                    # Skip thumbs cache directory
                    dirs[:] = [d for d in dirs if d != "thumbs"]
                    for fn in files:
                        arcname = fn if rel_root == "." else os.path.join(rel_root, fn).replace("\\", "/")
                        if arcname != "project.json" and project_zip_file(arcname):
                            zf.write(os.path.join(root, fn), arcname)
            self.send_bytes(buf.getvalue(), "application/zip", filename=f"{safe_name}.l2dproj.zip")
            return

        if path == "/api/image":
            qs = parse_qs(parsed.query)
            kind = qs.get("kind", [""])[0]
            lid = qs.get("id", [""])[0]
            if kind in ("crop", "local_crop", "part", "part_zoom", "thumb") and not valid_image_id(lid):
                self.send_json({"ok": False, "error": "画像IDが無効です"}, 400)
                return
            if kind == "source":
                fpath = os.path.join(PROJ_DIR, "source.png")
            elif kind == "source_bg":
                fpath = os.path.join(PROJ_DIR, "source_bg.png")
            elif kind == "crop":
                fpath = os.path.join(PROJ_DIR, f"crop_{lid}.png")
            elif kind == "local_crop":
                st = load_state()
                layer = next((layer for layer in st["layers"] if layer["id"] == lid), None)
                box = compute_part_crop_box(layer.get("part_bbox"), st["width"], st["height"]) if layer else None
                if not box or not os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    self.send_error(404)
                    return
                with make_local_crop(box) as crop:
                    buf = BytesIO()
                    crop.save(buf, format="PNG", compress_level=1)
                self.send_bytes(buf.getvalue(), "image/png")
                return
            elif kind == "part":
                fpath = os.path.join(PARTS_OUT_DIR, f"{lid}.png")
            elif kind == "part_zoom":
                fpath = os.path.join(PARTS_OUT_DIR, f"{lid}.png")
                if not os.path.exists(fpath):
                    self.send_response(404)
                    self.end_headers()
                    return
                img = Image.open(fpath).convert("RGBA")
                arr = np.array(img)
                ys, xs = np.where(arr[:, :, 3] > 5)
                if len(xs) > 0:
                    bw, bh = int(xs.max() - xs.min()) + 1, int(ys.max() - ys.min()) + 1
                    pad = max(16, int(max(bw, bh) * 0.14))
                    y0, y1 = max(0, int(ys.min()) - pad), min(img.height, int(ys.max()) + pad + 1)
                    x0, x1 = max(0, int(xs.min()) - pad), min(img.width, int(xs.max()) + pad + 1)
                    img = img.crop((x0, y0, x1, y1))
                buf = BytesIO()
                img.save(buf, format="PNG", compress_level=1)
                self.send_bytes(buf.getvalue(), "image/png")
                return
            elif kind == "thumb":
                fpath = os.path.join(PARTS_OUT_DIR, f"{lid}.png")
                if not os.path.exists(fpath):
                    self.send_response(404)
                    self.end_headers()
                    return
                tpath = os.path.join(THUMBS_OUT_DIR, f"{lid}.png")
                if (not os.path.exists(tpath)) or (os.path.getmtime(tpath) < os.path.getmtime(fpath)):
                    with Image.open(fpath) as source:
                        img = source if source.mode == "RGBA" else source.convert("RGBA")
                        box = img.getchannel("A").point([0] * 11 + [255] * 245).getbbox()
                        if box:
                            x0, y0, x1, y1 = box
                            pad = max(8, int((max(x1 - x0, y1 - y0) - 1) * 0.15))
                            img = img.crop((
                                max(0, x0 - pad), max(0, y0 - pad),
                                min(img.width, x1 + pad), min(img.height, y1 + pad),
                            ))
                        img.thumbnail((64, 64), Image.Resampling.LANCZOS)
                        img.save(tpath, format="PNG")
                with open(tpath, "rb") as f:
                    self.send_bytes(f.read(), "image/png")
                return
            elif kind == "composite":
                fpath = os.path.join(PROJ_DIR, "composite.png")
            else:
                self.send_response(404)
                self.end_headers()
                return

            if not os.path.exists(fpath):
                self.send_response(404)
                self.end_headers()
                return
            with open(fpath, "rb") as f:
                self.send_bytes(f.read(), "image/png")
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if not self.allow_local_request():
            return
        path = urlparse(self.path).path
        if path == "/api/batch/stop":
            self.handle_batch_stop()
            return
        if path == "/api/export_psd":
            self.handle_export_psd()
            return
        if path == "/api/temple_profile":
            self.handle_temple_profile()
            return
        if path == "/api/ref_8dir/generate":
            self.handle_ref8_generate()
            return
        if path == "/api/ref_expr/generate":
            self.handle_ref_expr_generate()
            return
        with PROJECT_LOCK:
            self.handle_post(path)

    def handle_temple_profile(self):
        from temple_parts import PROFILE_PROMPT
        try:
            body = self.read_json_body()
            if not isinstance(body, dict):
                raise InvalidProject("リクエスト形式が無効です")
            key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
            if not key:
                raise InvalidProject("Gemini APIキーを入力するか、側面画を読み込んでください")
            with PROJECT_LOCK:
                if CURRENT_BATCH and CURRENT_BATCH.running:
                    self.send_json({"ok": False, "error": "一括生成が終了してから操作してください"}, 409)
                    return
                revision = body.get("revision")
                check_reference_workspace(revision)
                st = load_state()
                if body.get("project_id") != st.get("project_id") or not st.get("source_exists"):
                    raise InvalidProject("元の立ち絵を読み込み直してください")
                ref, _ = build_head_decollete_ref(st, save_center=False)
            sheet = call_gemini_image(key, body.get("image_model") or "gemini-nano-banana-3",
                                      PROFILE_PROMPT, ref, "3:2", "2K")
            with PROJECT_LOCK:
                check_reference_workspace(revision)
            self.send_json({"ok": True, "png": pil_to_b64_png(sheet)})
        except ReferenceContextChanged as exc:
            self.send_json({"ok": False, "error": str(exc)}, 409)
        except (InvalidProject, ValueError, GeminiError, SafetyBlockError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception:
            self.send_json({"ok": False, "error": "側面画を生成できませんでした"}, 500)

    def handle_ref_expr_generate(self):
        try:
            body = self.read_json_body()
            if not isinstance(body, dict):
                raise InvalidProject("リクエスト形式が無効です")
            api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
            image_model = body.get("image_model") or "gemini-nano-banana-3"
            ekey = (body.get("expr") or "").strip()
            if ekey not in REF_EXPR_MAP:
                raise InvalidProject("無効な表情指定です")
            if not api_key:
                raise InvalidProject("Gemini APIキーを入力してください")

            with PROJECT_LOCK:
                if CURRENT_BATCH and CURRENT_BATCH.running:
                    self.send_json({"ok": False, "error": "一括生成が終了してから操作してください"}, 409)
                    return
                revision = body.get("workspace_revision", REFERENCE_WORKSPACE)
                check_reference_workspace(revision)
                st = load_state()
                if not st.get("source_exists") or not os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    raise InvalidProject("先にイラストをアップロードしてください")
                if "crop_scale" in body:
                    requested_scale = max(0.6, min(1.5, float(body["crop_scale"]) / 100.0))
                    if requested_scale != st.get("ref_expr_crop_scale", 1.0):
                        raise ReferenceContextChanged("表情参照の範囲設定が変わりました")
                settings = reference_settings(st, "ref_expr", ekey)
                api_size = body.get("api_size") or "1K"
                if api_size not in ("1K", "2K"):
                    api_size = "1K"
                ref_rgb, bg_hex = build_face_expr_ref(st)
                _, jp_label, expr_desc = REF_EXPR_MAP[ekey]
                prompt = TEMPLATE_FACE_EXPR.format(
                    jp_label=jp_label,
                    expr_desc=expr_desc,
                    bg_hex=bg_hex,
                )
                ref_b64 = pil_to_b64_png(ref_rgb)
                out_path = os.path.join(get_ref_expr_dir(), f"{ekey}.png")

            t0 = time.time()
            print(f"[REF_EXPR] {ekey} ({jp_label}) model={image_model} size={api_size} ...", flush=True)
            payload = {
                "contents": [{
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "image/png", "data": ref_b64}},
                    ]
                }],
                "generationConfig": {
                    "temperature": 0.3,
                    "responseModalities": ["IMAGE"],
                    "imageConfig": {"aspectRatio": "1:1", "imageSize": api_size},
                },
            }
            candidate = request_gemini(api_key, image_model, payload, timeout=240, attempts=2)
            gen_rgb = None
            for p in (candidate.get("content") or {}).get("parts") or []:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    gen_rgb = Image.open(BytesIO(base64.b64decode(inline["data"]))).convert("RGB")
                    break
            if gen_rgb is None:
                raise GeminiError("表情参照の生成画像が返されませんでした")
            print(f"[REF_EXPR] {ekey} finished in {time.time() - t0:.1f}s", flush=True)

            gen_arr = np.array(gen_rgb)
            rgba_arr = chroma_key_to_rgba(gen_arr, bg_hex)
            save_generated_reference(Image.fromarray(rgba_arr, "RGBA"), out_path, "ref_expr", ekey, settings, revision)
            self.send_json({"ok": True, "expr": ekey})
        except ReferenceContextChanged as e:
            self.send_json({"ok": False, "error": str(e)}, 409)
        except SafetyBlockError as e:
            self.send_json({"ok": False, "error": str(e)}, 422)
        except GeminiError as e:
            self.send_json({"ok": False, "error": str(e)}, 502)
        except (InvalidProject, ValueError) as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            self.send_json({"ok": False, "error": "表情参照の生成中にエラーが発生しました"}, 500)

    def handle_ref8_generate(self):
        try:
            body = self.read_json_body()
            if not isinstance(body, dict):
                raise InvalidProject("リクエスト形式が無効です")
            api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
            image_model = body.get("image_model") or "gemini-nano-banana-3"
            dkey = (body.get("dir") or "").strip()
            if dkey not in REF8_DIR_MAP:
                raise InvalidProject("無効な方向指定です")
            if not api_key:
                raise InvalidProject("Gemini APIキーを入力してください")

            # Acquire PROJECT_LOCK only briefly to read state and prepare reference images
            with PROJECT_LOCK:
                if CURRENT_BATCH and CURRENT_BATCH.running:
                    self.send_json({"ok": False, "error": "一括生成が終了してから操作してください"}, 409)
                    return
                revision = body.get("workspace_revision", REFERENCE_WORKSPACE)
                check_reference_workspace(revision)
                st = load_state()
                if not st.get("source_exists") or not os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    raise InvalidProject("先にイラストをアップロードしてください")

                ax, ay = st.get("ref8_angle_x", 45), st.get("ref8_angle_y", 30)
                if (body.get("angle_x", ax) != ax or body.get("angle_y", ay) != ay
                        or ("crop_scale" in body and float(body["crop_scale"]) / 100 != st.get("ref8_crop_scale", 0.72))):
                    raise ReferenceContextChanged("頭部参照の角度または範囲設定が変わりました")
                settings = reference_settings(st, "ref_8dir", dkey)

                api_size = body.get("api_size") or "1K"
                if api_size not in ("1K", "2K"):
                    api_size = "1K"

                ref_rgb, bg_hex = build_head_decollete_ref(st)
                bg_rgb = hex_to_rgb(bg_hex)
                _, jp_label, sx, sy, _ = REF8_DIR_MAP[dkey]
                ax_signed = sx * ax
                ay_signed = sy * ay
                anatomy_cues = build_ref8_anatomy_cues(sx, sy, ax, ay)

                ref8_dir = get_ref8_dir()
                diag_parents = REF8_DIAGONAL_PARENTS.get(dkey)
                used_xy_refs = False
                parts_payload = None
                if diag_parents:
                    px_path = active_reference_path(st, "ref_8dir", diag_parents[0])
                    py_path = active_reference_path(st, "ref_8dir", diag_parents[1])
                    if px_path and py_path:
                        def load_on_bg(fp):
                            with Image.open(fp) as im:
                                rgba = im.convert("RGBA")
                            bg_im = Image.new("RGBA", rgba.size, (*bg_rgb, 255))
                            return Image.alpha_composite(bg_im, rgba).convert("RGB")
                        x_ref = load_on_bg(px_path)
                        y_ref = load_on_bg(py_path)
                        prompt = TEMPLATE_HEAD_8DIR_DIAGONAL.format(
                            anatomy_cues=anatomy_cues,
                            ax_signed=ax_signed,
                            ay_signed=ay_signed,
                            bg_hex=bg_hex,
                        )
                        parts_payload = [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(ref_rgb)}},
                            {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(x_ref)}},
                            {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(y_ref)}},
                        ]
                        used_xy_refs = True

                if parts_payload is None:
                    if sy == 0:
                        axis_lock_rule = (
                            "PURE HORIZONTAL YAW ONLY (Pitch = 0°, Roll = 0°): Keep the horizontal eye-line level (do NOT tilt chin up/down or roll head sideways), "
                            "while rotating the head strongly left/right."
                        )
                    elif sx == 0:
                        axis_lock_rule = (
                            "PURE VERTICAL PITCH ONLY (Yaw = 0°, Roll = 0°): Keep the face centered symmetrically left-to-right (do NOT turn left/right or roll sideways), "
                            "while tilting the chin strongly up/down."
                        )
                    else:
                        axis_lock_rule = (
                            "NO HEAD ROLL (Roll = 0°): Combine horizontal yaw and vertical pitch cleanly without tilting the head sideways."
                        )
                    prompt = TEMPLATE_HEAD_8DIR.format(
                        anatomy_cues=anatomy_cues,
                        ax_signed=ax_signed,
                        ay_signed=ay_signed,
                        axis_lock_rule=axis_lock_rule,
                        bg_hex=bg_hex,
                    )
                    parts_payload = [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(ref_rgb)}},
                    ]
                out_path = os.path.join(ref8_dir, f"{dkey}.png")

            # Run Gemini API call OUTSIDE PROJECT_LOCK so 4 directions execute truly in parallel
            t0 = time.time()
            mode_tag = "XY-synth(3-ref)" if used_xy_refs else "axis-lock"
            print(f"[REF8] {dkey} ({jp_label} X{ax_signed:+d} Y{ay_signed:+d}) [{mode_tag}] model={image_model} size={api_size} ...", flush=True)
            payload = {
                "contents": [{"parts": parts_payload}],
                "generationConfig": {
                    "temperature": 0.5,
                    "responseModalities": ["IMAGE"],
                    "imageConfig": {"aspectRatio": "1:1", "imageSize": api_size},
                },
            }
            candidate = request_gemini(api_key, image_model, payload, timeout=240, attempts=2)
            gen_rgb = None
            for p in (candidate.get("content") or {}).get("parts") or []:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    gen_rgb = Image.open(BytesIO(base64.b64decode(inline["data"]))).convert("RGB")
                    break
            if gen_rgb is None:
                raise GeminiError("8方向参照の生成画像が返されませんでした")
            print(f"[REF8] {dkey} finished in {time.time() - t0:.1f}s", flush=True)

            gen_arr = np.array(gen_rgb)
            rgba_arr = chroma_key_to_rgba(gen_arr, bg_hex)
            save_generated_reference(Image.fromarray(rgba_arr, "RGBA"), out_path, "ref_8dir", dkey, settings, revision)
            self.send_json({"ok": True, "dir": dkey, "angle_x": ax, "angle_y": ay, "xy_synth": used_xy_refs})
        except ReferenceContextChanged as e:
            self.send_json({"ok": False, "error": str(e)}, 409)
        except SafetyBlockError as e:
            self.send_json({"ok": False, "error": str(e)}, 422)
        except GeminiError as e:
            self.send_json({"ok": False, "error": str(e)}, 502)
        except (InvalidProject, ValueError) as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            self.send_json({"ok": False, "error": "8方向参照の生成中にエラーが発生しました"}, 500)

    def handle_export_psd(self):
        try:
            body = self.read_json_body()
        except ValueError:
            self.send_json({"ok": False, "error": "PSDの書き出し設定が無効です"}, 400)
            return
        if not isinstance(body, dict):
            self.send_json({"ok": False, "error": "PSDの書き出し設定が無効です"}, 400)
            return
        if not PSD_EXPORT_LOCK.acquire(blocking=False):
            self.send_json({"ok": False, "error": "PSDを書き出し中です"}, 409)
            return
        try:
            with tempfile.TemporaryDirectory(prefix=".l2d-export-", dir=BASE_DIR) as temp:
                snapshot = Path(temp)
                source = Path(PROJ_DIR) / "source.png"
                with PROJECT_LOCK:
                    if CURRENT_BATCH and CURRENT_BATCH.running:
                        self.send_json({"ok": False, "error": "一括生成が終了してから操作してください"}, 409)
                        return
                    st = load_state()
                    if not st.get("source_exists") or not source.is_file():
                        self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                        return
                    source_version = source.stat()
                    res = body.get("resolution") or st.get("resolution", "orig")
                    tw, th = get_target_canvas_size(st, res)
                    suffix = f"_{res}" if res in ("2K", "4K", "8K") else ""
                    name = sanitize_project_id(st["project_name"]) if st.get("project_name") else "live2d_parts"
                    filename = f"{name}{suffix}.psd"
                    # Copy compressed inputs so edits can continue while this snapshot is exported.
                    for layer in st["layers"]:
                        part = Path(PARTS_OUT_DIR) / f"{layer['id']}.png"
                        if part.is_file():
                            shutil.copyfile(part, snapshot / part.name)
                    ref8_snap = snapshot / "ref_8dir"
                    ref8_box = compute_ref8_box(st, tw, th)
                    for key, *_ in REF8_DIRECTIONS:
                        rp = active_reference_path(st, "ref_8dir", key)
                        if rp:
                            ref8_snap.mkdir(exist_ok=True)
                            shutil.copyfile(rp, ref8_snap / rp.name)
                    ref_expr_snap = snapshot / "ref_expr"
                    ref_expr_box = compute_ref_expr_box(st, tw, th)
                    for key, *_ in REF_EXPRESSIONS:
                        ep = active_reference_path(st, "ref_expr", key)
                        if ep:
                            ref_expr_snap.mkdir(exist_ok=True)
                            shutil.copyfile(ep, ref_expr_snap / ep.name)

                output = snapshot / filename
                def export_layers_iter():
                    yield from iter_layer_items_bottom_to_top(st, tw, th, parts_dir=snapshot)
                    yield from iter_ref8_psd_layers(st, tw, th, ref8_snap, ref8_box)
                    yield from iter_ref_expr_psd_layers(st, tw, th, ref_expr_snap, ref_expr_box)
                write_psd(export_layers_iter(), tw, th, output)
                try:
                    with output.open("rb") as f:
                        self.send_binary_headers(os.fstat(f.fileno()).st_size, "application/octet-stream", filename)
                        with suppress(OSError):
                            shutil.copyfileobj(f, self.wfile, length=1024 * 1024)
                finally:
                    with PROJECT_LOCK:
                        # A project loaded during the export should not receive the old PSD.
                        try:
                            current_source = source.stat()
                            same_source = os.path.samestat(current_source, source_version) and (
                                current_source.st_mtime_ns == source_version.st_mtime_ns
                            )
                            if same_source and load_state().get("project_id") == st.get("project_id"):
                                output.replace(Path(PROJ_DIR) / filename)
                        except OSError:
                            pass
        except ConnectionError:
            pass
        except PsdSizeError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            self.send_json({"ok": False, "error": "PSDの書き出しに失敗しました"}, 500)
        finally:
            PSD_EXPORT_LOCK.release()

    def handle_batch_stop(self):
        try:
            body = self.read_json_body()
        except ValueError:
            self.send_json({"ok": False, "error": "停止リクエストが無効です"}, 400)
            return
        batch = CURRENT_BATCH
        if isinstance(body, dict) and batch and batch.id == body.get("id"):
            batch.stop_event.set()
            self.send_json({"ok": True})
        else:
            self.send_json({"ok": False, "error": "対象の一括生成が見つかりません"}, 404)

    def handle_post(self, path):
        global CURRENT_BATCH

        try:
            if CURRENT_BATCH and CURRENT_BATCH.running and path != "/api/composite":
                if path != "/api/project/import_zip":
                    self.read_json_body()
                self.send_json({"ok": False, "error": "一括生成が終了してから操作してください"}, 409)
                return

            if path == "/api/project/import_zip":
                raw_length = self.headers.get("Content-Length", "")
                if not raw_length.isdecimal() or len(raw_length) > 10 or int(raw_length) == 0:
                    raise InvalidProject("ZIPファイルのサイズが無効です")
                length = int(raw_length)
                if length > MAX_ZIP_SIZE:
                    self.send_json({"ok": False, "error": "ZIPファイルが大きすぎます (上限512 MiB)"}, 413)
                    return
                with tempfile.TemporaryFile(mode="w+b") as archive:
                    while length:
                        chunk = self.rfile.read(min(length, 1024**2))
                        if not chunk:
                            raise InvalidProject("ZIPファイルが途中で終了しました")
                        archive.write(chunk)
                        length -= len(chunk)
                    st = import_project_zip(archive)
                self.send_json({"ok": True, "name": st["project_name"], "id": st["project_id"]})
                return

            try:
                body = self.read_json_body()
            except ValueError:
                if path != "/api/import_plan_json":
                    raise
                raise InvalidProject("リクエストのJSONが無効です") from None
            if path in ("/api/generate_part", "/api/split_part", "/api/clear_part_image", "/api/upload_part_image", "/api/decompose_back_hair"):
                if not valid_image_id(body.get("id")):
                    raise InvalidProject("レイヤーIDが無効です")

            if path == "/api/batch/start":
                api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                parallel = body.get("parallel")
                if "api_resolution" in body and body["api_resolution"] not in API_RESOLUTIONS:
                    raise InvalidProject("API生成サイズが無効です")
                if not api_key:
                    raise InvalidProject("Gemini APIキーを入力してください")
                if type(parallel) is not int or not 1 <= parallel <= MAX_BATCH_PARALLEL:
                    raise InvalidProject(f"同時送信数は1〜{MAX_BATCH_PARALLEL}件にしてください")
                st = load_state()
                if not st.get("source_exists") or not os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    raise InvalidProject("先にイラストをアップロードしてください")
                candidates = st["layers"]
                scoped = "layer_ids" in body
                if scoped:
                    layer_ids = body["layer_ids"]
                    if (not isinstance(layer_ids, list) or not 1 <= len(layer_ids) <= len(candidates)
                            or not all(valid_image_id(layer_id) for layer_id in layer_ids)):
                        raise InvalidProject("生成対象のレイヤーIDが無効です")
                    target_ids = set(layer_ids)
                    candidates = [layer for layer in candidates if layer["id"] in target_ids]
                    if len(candidates) != len(layer_ids):
                        raise InvalidProject("生成対象のレイヤーが見つからないか、IDが重複しています")
                layers = [
                    layer for layer in candidates
                    if not os.path.isfile(os.path.join(PARTS_OUT_DIR, f"{layer['id']}.png"))
                ]
                if not layers:
                    raise InvalidProject("未生成のパーツはありません")
                batch = GenerationBatch(len(layers), parallel, scoped=scoped)
                # The key stays in this thread's arguments. It never enters the batch status.
                worker = threading.Thread(
                    target=batch.run, args=(st, layers, {**body, "api_key": api_key}), daemon=True,
                )
                worker.start()
                CURRENT_BATCH = batch
                self.send_json({"batch": batch.snapshot()}, 202)
                return

            if path == "/api/project/new":
                clear_working_project()
                st = default_state()
                save_state(st)
                self.send_json({"ok": True})
                return

            if path == "/api/project/save":
                name = (body.get("name") or "").strip()
                if not name:
                    self.send_json({"ok": False, "error": "プロジェクト名を入力してください"}, 400)
                    return
                overwrite = bool(body.get("overwrite", False))
                req_id = (body.get("id") or "").strip()
                pid = sanitize_project_id(req_id) if req_id else sanitize_project_id(name)
                target_dir = safe_project_dir(pid)

                if os.path.exists(target_dir) and not overwrite:
                    self.send_json({
                        "ok": False,
                        "exists": True,
                        "id": pid,
                        "error": f"同名のプロジェクト「{name}」が既に存在します。",
                    }, 409)
                    return

                st = load_state()
                st["project_id"] = pid
                st["project_name"] = name
                st["updated_at"] = time.time()
                save_state(st)

                if os.path.exists(target_dir):
                    shutil.rmtree(target_dir)
                copy_project_files(PROJ_DIR, target_dir, exclude_names={"thumbs"})
                generate_project_thumb(target_dir)
                self.send_json({"ok": True, "id": pid, "name": name})
                return

            if path == "/api/project/load":
                pid = (body.get("id") or "").strip()
                target_dir = safe_project_dir(pid)
                meta_path = os.path.join(target_dir, "project.json")
                if not os.path.isdir(target_dir) or not os.path.exists(meta_path):
                    self.send_json({"ok": False, "error": "指定されたプロジェクトが見つかりません"}, 404)
                    return
                clear_working_project()
                copy_project_files(target_dir, PROJ_DIR, exclude_names={"thumb_source.png"})
                st = load_state()
                st["project_id"] = pid
                if not st.get("project_name"):
                    st["project_name"] = pid
                save_state(st)
                if st.get("source_exists") and not os.path.exists(os.path.join(PROJ_DIR, "source_bg.png")):
                    build_bg_and_crops(st)
                self.send_json({"ok": True, "id": pid, "name": st.get("project_name", pid)})
                return

            if path == "/api/project/delete":
                pid = (body.get("id") or "").strip()
                target_dir = safe_project_dir(pid)
                if not os.path.isdir(target_dir):
                    self.send_json({"ok": False, "error": "指定されたプロジェクトが見つかりません"}, 404)
                    return
                shutil.rmtree(target_dir)
                st = load_state()
                if st.get("project_id") == pid:
                    st["project_id"] = ""
                    save_state(st)
                self.send_json({"ok": True})
                return

            if path == "/api/upload_source":
                img_bytes = decode_data_url(body["data_url"])
                img = Image.open(BytesIO(img_bytes)).convert("RGBA")
                img.save(os.path.join(PROJ_DIR, "source.png"))
                img.save(os.path.join(PROJ_DIR, "source_orig.png"))
                st = load_state()
                st["source_exists"] = True
                st["is_apose"] = False
                st["width"], st["height"] = img.size
                change_reference_workspace(st)
                clear_part_crops(st)
                if "chroma_key_hex" in body:
                    st["chroma_key_hex"] = body["chroma_key_hex"]
                if not st.get("layers"):
                    st["recommended_crops"] = compute_auto_fit_crops(img)
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "width": img.size[0], "height": img.size[1]})
                return

            if path == "/api/auto_fit_crops":
                src_path = os.path.join(PROJ_DIR, "source.png")
                if not os.path.exists(src_path):
                    self.send_json({"ok": False, "error": "先にイラストを読み込んでください"}, 400)
                    return
                img = Image.open(src_path).convert("RGBA")
                st = load_state()
                st["recommended_crops"] = compute_auto_fit_crops(img)
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "recommended_crops": st["recommended_crops"]})
                return

            if path == "/api/convert_apose":
                api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                image_model = body.get("image_model") or "gemini-nano-banana-3"
                if not api_key:
                    self.send_json({"ok": False, "error": "Gemini APIキーを入力してください"}, 400)
                    return
                orig_path = os.path.join(PROJ_DIR, "source_orig.png")
                src_path = orig_path if os.path.exists(orig_path) else os.path.join(PROJ_DIR, "source.png")
                if not os.path.exists(src_path):
                    self.send_json({"ok": False, "error": "先にイラストをアップロードしてください"}, 400)
                    return

                st = load_state()
                orig_img = Image.open(src_path).convert("RGBA")
                bg_hex = st.get("chroma_key_hex", "#00FF00")
                bg_rgb = hex_to_rgb(bg_hex)
                w, h = orig_img.size
                bg = Image.new("RGBA", (w, h), (*bg_rgb, 255))
                ref_bg = Image.alpha_composite(bg, orig_img).convert("RGB")
                ref_bg, aspect, frame = pad_to_model_aspect(ref_bg, bg_rgb)

                prompt = TEMPLATE_APOSE.format(bg_hex=bg_hex)
                api_size = choose_api_image_size(max(w, h), body.get("api_resolution", st.get("api_resolution", "auto")))
                gen_rgb = call_gemini_image(api_key, image_model, prompt, ref_bg, aspect, api_size, temperature=0.3)

                if not os.path.exists(orig_path):
                    orig_img.save(orig_path)
                gen_rgb.save(os.path.join(RAW_OUT_DIR, "source_apose_raw.png"))
                tw, th = orig_img.size
                resized = np.array(resize_generated_image(gen_rgb, (tw, th), frame))
                rgba_arr = chroma_key_to_rgba(resized, bg_hex)
                apose_rgba = Image.fromarray(rgba_arr, "RGBA")
                apose_rgba.save(os.path.join(PROJ_DIR, "source.png"))

                st["width"], st["height"] = tw, th
                st["is_apose"] = True
                change_reference_workspace(st)
                clear_part_crops(st)
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "width": tw, "height": th})
                return

            if path == "/api/restore_orig_source":
                orig_path = os.path.join(PROJ_DIR, "source_orig.png")
                if not os.path.exists(orig_path):
                    self.send_json({"ok": False, "error": "元ポーズのバックアップがありません"}, 400)
                    return
                orig_img = Image.open(orig_path).convert("RGBA")
                orig_img.save(os.path.join(PROJ_DIR, "source.png"))
                st = load_state()
                st["width"], st["height"] = orig_img.size
                st["is_apose"] = False
                change_reference_workspace(st)
                clear_part_crops(st)
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "width": orig_img.size[0], "height": orig_img.size[1]})
                return

            if path == "/api/temple_parts":
                ids = add_temple_parts(load_state(), body)
                self.send_json({"ok": True, "ids": ids})
                return

            if path == "/api/update_state":
                st = load_state()
                old_background = st["chroma_key_hex"], st["recommended_crops"]
                if "layers" in body:
                    validate_layers(body["layers"])
                    st["layers"] = body["layers"]
                if "chroma_key_hex" in body:
                    st["chroma_key_hex"] = body["chroma_key_hex"]
                if "resolution" in body:
                    if body["resolution"] not in ("orig", "2K", "4K", "8K"):
                        raise InvalidProject("PSD出力サイズが無効です")
                    st["resolution"] = body["resolution"]
                if "api_resolution" in body:
                    if body["api_resolution"] not in API_RESOLUTIONS:
                        raise InvalidProject("API生成サイズが無効です")
                    st["api_resolution"] = body["api_resolution"]
                if "native_alpha" in body:
                    if type(body["native_alpha"]) is not bool:
                        raise InvalidProject("透過PNGの設定が無効です")
                    st["native_alpha"] = body["native_alpha"]
                if "use_part_crops" in body:
                    if type(body["use_part_crops"]) is not bool:
                        raise InvalidProject("パーツ別クロップの設定が無効です")
                    st["use_part_crops"] = body["use_part_crops"]
                if "smart_res" in body:
                    st["smart_res"] = bool(body["smart_res"])
                if "recommended_crops" in body:
                    validate_crops(body["recommended_crops"])
                    st["recommended_crops"] = body["recommended_crops"]
                save_state(st)
                if st.get("source_exists") and old_background != (st["chroma_key_hex"], st["recommended_crops"]):
                    build_bg_and_crops(st)
                self.send_json({"ok": True})
                return

            if path == "/api/load_preset":
                st = load_state()
                st["layers"] = [
                    {
                        "id": lid,
                        "name_jp": jp,
                        "crop_source": crop,
                        "blend_mode": blend,
                        "part_task": task,
                        "inpaint_instruction": inp,
                        "visible": True,
                        "opacity": 255,
                    }
                    for (lid, jp, crop, blend, task, inp) in UNIVERSAL_PRESET_LAYERS
                ]
                save_state(st)
                self.send_json({"ok": True, "count": len(st["layers"])})
                return

            if path == "/api/import_workspace":
                src_ws = os.path.join(BASE_DIR, "_work", "source.png")
                parts_ws = os.path.join(BASE_DIR, "parts")
                if not os.path.exists(src_ws):
                    self.send_json({"ok": False, "error": "ワークスペースに _work/source.png が見つかりません"}, 400)
                    return
                src = Image.open(src_ws).convert("RGBA")
                src.save(os.path.join(PROJ_DIR, "source.png"))
                st = default_state()
                st["source_exists"] = True
                st["width"], st["height"] = src.size
                change_reference_workspace(st)

                # Preserve our verified front-to-back order if present
                ordered_names = [
                    "01_帽子・頭リボン.png", "02_前髪・横髪.png", "03_目・眉.png", "04_口.png",
                    "10_右腕_向かって左.png", "09_ケープ・首元リボン.png", "05_顔ベース・首・耳飾り.png",
                    "06_左ツインテール.png", "07_右ツインテール.png", "12_腰リボン.png",
                    "14_スカート.png", "13_胴体・ニット.png", "11_左腕_向かって右.png",
                    "16_ブーツ.png", "15_脚・タイツ.png", "08_後ろ髪.png",
                    "17_右羽_向かって左.png", "18_左羽_向かって右.png",
                ]
                existing = set(os.listdir(parts_ws)) if os.path.exists(parts_ws) else set()
                files = [f for f in ordered_names if f in existing] + sorted(
                    [f for f in existing if f.endswith(".png") and f not in ordered_names]
                )

                layers = []
                for idx, fname in enumerate(files, 1):
                    lid = f"ws_{idx:03d}"
                    img = Image.open(os.path.join(parts_ws, fname)).convert("RGBA")
                    img.save(os.path.join(PARTS_OUT_DIR, f"{lid}.png"))
                    layers.append({
                        "id": lid,
                        "name_jp": os.path.splitext(fname)[0],
                        "crop_source": "full_body",
                        "blend_mode": "normal",
                        "part_task": f"Isolate {os.path.splitext(fname)[0]}",
                        "inpaint_instruction": "Inpaint occluded areas cleanly.",
                        "visible": True,
                        "opacity": 255,
                    })
                st["layers"] = layers
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "count": len(layers)})
                return

            if path == "/api/ai_plan":
                api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                planner_model = body.get("planner_model") or "gemini-4-neon"
                if not api_key:
                    self.send_json({"ok": False, "error": "Gemini APIキーを入力してください"}, 400)
                    return
                src_path = os.path.join(PROJ_DIR, "source.png")
                if not os.path.exists(src_path):
                    self.send_json({"ok": False, "error": "先にイラストをアップロードしてください"}, 400)
                    return

                img = Image.open(src_path).convert("RGBA")
                plan = call_gemini_json(api_key, planner_model, PLANNER_PROMPT, img, temperature=0.2)
                st = load_state()
                st["chroma_key_hex"] = plan.get("chroma_key_hex", "#00FF00")
                if "recommended_crops" in plan:
                    st["recommended_crops"] = ensure_lower_crop_covers_bottom(plan["recommended_crops"], img)
                layers = []
                for l in plan.get("layers_front_to_back", []):
                    layer = {
                        "id": l["id"],
                        "name_jp": l["name_jp"],
                        "crop_source": l.get("crop_source", "full_body"),
                        "blend_mode": l.get("blend_mode", "normal"),
                        "part_task": l.get("part_task", ""),
                        "inpaint_instruction": l.get("inpaint_instruction", ""),
                        "visible": True,
                        "opacity": 255,
                    }
                    bbox = l.get("part_bbox")
                    mode = l.get("part_crop_mode")
                    if layer["blend_mode"] == "normal" and mode in ("local", "context") and compute_part_crop_box(bbox, *img.size):
                        layer.update(part_bbox=bbox, part_crop_mode=mode)
                    layers.append(layer)
                validate_layers(layers)
                validate_crops(st["recommended_crops"])
                st["layers"] = layers
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "count": len(layers)})
                return

            if path == "/api/import_plan_json":
                if not isinstance(body, dict):
                    raise InvalidProject("リクエストのJSONはオブジェクトである必要があります")
                raw_text = body.get("json_text", "")
                if isinstance(body.get("plan"), dict):
                    plan = body["plan"]
                else:
                    if not isinstance(raw_text, str) or not raw_text.strip():
                        raise InvalidProject("設計JSONを貼り付けてください")
                    text = raw_text.strip()
                    if text.startswith("```"):
                        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
                        if text.endswith("```"):
                            text = text[:-3].strip()
                    try:
                        plan = json.loads(text)
                    except ValueError as e:
                        raise InvalidProject(f"JSONの構文エラーです: {e}") from None
                if not isinstance(plan, dict):
                    raise InvalidProject("JSONのルートはオブジェクト ({...}) である必要があります")

                raw_layers = plan.get("layers_front_to_back")
                if raw_layers is None:
                    raw_layers = plan.get("layers")
                if not isinstance(raw_layers, list) or not 1 <= len(raw_layers) <= 512:
                    raise InvalidProject("layers_front_to_back（または layers）に1〜512件のレイヤーが必要です")
                if not all(isinstance(layer, dict) for layer in raw_layers):
                    raise InvalidProject("各レイヤーはJSONオブジェクトである必要があります")

                st = load_state()
                src_path = os.path.join(PROJ_DIR, "source.png")
                src_img = None
                if os.path.isfile(src_path):
                    with Image.open(src_path) as source:
                        src_img = source.convert("RGBA")
                if "chroma_key_hex" in plan:
                    chroma = plan["chroma_key_hex"]
                    if not isinstance(chroma, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", chroma):
                        raise InvalidProject("背景色が無効です")
                    st["chroma_key_hex"] = chroma
                if "recommended_crops" in plan:
                    validate_crops(plan["recommended_crops"])
                    crops = dict(plan["recommended_crops"])
                    if src_img is not None:
                        crops = ensure_lower_crop_covers_bottom(crops, src_img)
                    st["recommended_crops"] = crops

                layers = []
                seen_ids = set()
                for idx_l, l in enumerate(raw_layers, 1):
                    raw_id = str(l.get("id") or "").strip()
                    base_id = re.sub(r"[^\w-]+", "_", raw_id).strip("_-")[:200]
                    if not valid_image_id(base_id):
                        base_id = f"{idx_l:03d}_part"
                    safe_id = base_id
                    n_dup = 2
                    while safe_id.casefold() in seen_ids:
                        suffix = f"_{n_dup}"
                        safe_id = base_id[:200 - len(suffix)] + suffix
                        n_dup += 1
                    seen_ids.add(safe_id.casefold())
                    visible = l.get("visible", True)
                    if not isinstance(visible, bool):
                        raise InvalidProject("レイヤーの表示設定が無効です")
                    layer = {
                        "id": safe_id,
                        "name_jp": str(l.get("name_jp") or safe_id),
                        "crop_source": str(l.get("crop_source") or "full_body"),
                        "blend_mode": str(l.get("blend_mode") or "normal"),
                        "part_task": str(l.get("part_task") or ""),
                        "inpaint_instruction": str(l.get("inpaint_instruction") or ""),
                        "visible": visible,
                        "opacity": l.get("opacity", 255),
                    }
                    bbox = l.get("part_bbox")
                    mode = l.get("part_crop_mode")
                    if src_img is not None and layer["blend_mode"] == "normal" and mode in ("local", "context") and compute_part_crop_box(bbox, *src_img.size):
                        layer.update(part_bbox=bbox, part_crop_mode=mode)
                    layers.append(layer)

                validate_layers(layers)
                st["layers"] = layers
                if src_img is not None:
                    for box in st["recommended_crops"].values():
                        if compute_crop_box(box, *src_img.size)[2] ** 2 > MAX_PROJECT_PIXELS:
                            raise InvalidProject("クロップ画像が大きすぎます")
                    build_bg_and_crops(st)
                save_state(st)
                self.send_json({"ok": True, "count": len(layers)})
                return

            if path == "/api/generate_part":
                api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                if not api_key:
                    raise InvalidProject("Gemini APIキーを入力してください")
                st = load_state()
                layer = next((layer for layer in st["layers"] if layer["id"] == body["id"]), None)
                if not layer:
                    self.send_json({"ok": False, "error": "レイヤーが見つかりません"}, 404)
                    return
                if not st.get("source_exists") or not os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    raise InvalidProject("先にイラストをアップロードしてください")
                result = generate_layer_image(st, layer, {**body, "api_key": api_key})
                self.send_json(result)
                return

            if path == "/api/split_part":
                st = load_state()
                lid = body["id"]
                api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                planner_model = body.get("planner_model") or "gemini-4-neon"
                manual_names = [x.strip() for x in body.get("manual_names", []) if x.strip()]

                idx = next((i for i, l in enumerate(st["layers"]) if l["id"] == lid), None)
                if idx is None:
                    self.send_json({"ok": False, "error": "レイヤーが見つかりません"}, 404)
                    return
                parent = st["layers"][idx]
                parent_path = os.path.join(PARTS_OUT_DIR, f"{lid}.png")
                if not os.path.exists(parent_path):
                    self.send_json({"ok": False, "error": "先にこのパーツの画像を生成してください"}, 400)
                    return

                bg_hex = st.get("chroma_key_hex", "#00FF00")
                ref_rgb, _ = make_part_square_ref(parent_path, st["width"], st["height"], bg_hex)

                new_layers = []
                if manual_names and not api_key:
                    # Pure manual split without planner API call
                    for n_i, name_jp in enumerate(manual_names, 1):
                        sub_id = f"{lid}_sub{n_i}_{int(time.time()) % 10000}"
                        new_layers.append({
                            "id": sub_id,
                            "name_jp": name_jp,
                            "crop_source": "parent_part",
                            "source_part_id": lid,
                            "blend_mode": "multiply" if ("影" in name_jp) else "normal",
                            "part_task": f"From this isolated part image ({parent['name_jp']}), isolate ONLY the sub-part: {name_jp}.",
                            "inpaint_instruction": "Naturally inpaint any small occluded areas behind foreground sub-parts so there are no gaps when animated.",
                            "visible": True,
                            "opacity": 255,
                        })
                else:
                    if not api_key:
                        self.send_json({"ok": False, "error": "AI分割提案には Gemini APIキーが必要です（手動でパーツ名を入力すればAPIなしでも作成できます）"}, 400)
                        return
                    hint = (
                        f"The user specifically wants to split it into these sub-parts (front-to-back): {', '.join(manual_names)}."
                        if manual_names
                        else "Choose the most useful 2 to 4 Live2D sub-parts automatically."
                    )
                    prompt = SPLIT_PLANNER_PROMPT.format(parent_name=parent["name_jp"], manual_hint=hint)
                    plan = call_gemini_json(api_key, planner_model, prompt, ref_rgb, temperature=0.2)
                    for n_i, sl in enumerate(plan.get("sub_layers_front_to_back", []), 1):
                        suf = "".join(c for c in sl.get("suffix", f"sub{n_i}") if c.isalnum() or c == "_") or f"sub{n_i}"
                        sub_id = f"{lid}_{suf}_{int(time.time()) % 10000}"
                        new_layers.append({
                            "id": sub_id,
                            "name_jp": sl.get("name_jp", f"{parent['name_jp']}_{n_i}"),
                            "crop_source": "parent_part",
                            "source_part_id": lid,
                            "blend_mode": sl.get("blend_mode", "normal"),
                            "part_task": sl.get("part_task", ""),
                            "inpaint_instruction": sl.get("inpaint_instruction", ""),
                            "visible": True,
                            "opacity": 255,
                        })

                if not new_layers:
                    self.send_json({"ok": False, "error": "分割レイヤーを作成できませんでした"}, 500)
                    return

                # Hide original parent as non-destructive backup and insert sub-layers right above it
                layers = st["layers"][:idx] + new_layers + st["layers"][idx:]
                validate_layers(layers)
                parent["visible"] = False
                st["layers"] = layers
                save_state(st)
                self.send_json({"ok": True, "created_ids": [l["id"] for l in new_layers]})
                return

            if path == "/api/clear_part_image":
                lid = body["id"]
                p = os.path.join(PARTS_OUT_DIR, f"{lid}.png")
                if os.path.exists(p):
                    os.remove(p)
                self.send_json({"ok": True, "id": lid})
                return

            if path == "/api/ref_8dir/settings":
                st = load_state()
                ax = max(5, min(55, int(round(int(body.get("angle_x", st.get("ref8_angle_x", 45))) / 5.0)) * 5))
                ay = max(5, min(40, int(round(int(body.get("angle_y", st.get("ref8_angle_y", 30))) / 5.0)) * 5))
                st["ref8_angle_x"] = ax
                st["ref8_angle_y"] = ay
                if "crop_scale" in body:
                    st["ref8_crop_scale"] = max(0.45, min(1.0, float(body["crop_scale"]) / 100.0))
                save_state(st)
                if st.get("source_exists") and os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    build_head_decollete_ref(st)
                self.send_json({
                    "ok": True,
                    "angle_x": ax,
                    "angle_y": ay,
                    "crop_scale": int(round(float(st.get("ref8_crop_scale", 0.72)) * 100)),
                })
                return

            if path == "/api/ref_8dir/clear":
                dkey = (body.get("dir") or "all").strip()
                ref8_dir = get_ref8_dir()
                if dkey == "all":
                    for key in [d[0] for d in REF8_DIRECTIONS] + ["sheet_3x3"]:
                        fp = os.path.join(ref8_dir, f"{key}.png")
                        if os.path.isfile(fp):
                            os.remove(fp)
                elif dkey in REF8_DIR_MAP:
                    fp = os.path.join(ref8_dir, f"{dkey}.png")
                    if os.path.isfile(fp):
                        os.remove(fp)
                else:
                    raise InvalidProject("無効な方向指定です")
                self.send_json({"ok": True, "dir": dkey})
                return

            if path == "/api/ref_expr/settings":
                st = load_state()
                if "crop_scale" in body:
                    st["ref_expr_crop_scale"] = max(0.6, min(1.5, float(body["crop_scale"]) / 100.0))
                save_state(st)
                if st.get("source_exists") and os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    build_face_expr_ref(st)
                self.send_json({
                    "ok": True,
                    "crop_scale": int(round(float(st.get("ref_expr_crop_scale", 1.0)) * 100)),
                })
                return

            if path == "/api/ref_expr/clear":
                ekey = (body.get("expr") or "all").strip()
                ref_dir = get_ref_expr_dir()
                if ekey == "all":
                    for key in [e[0] for e in REF_EXPRESSIONS] + ["sheet_expr"]:
                        fp = os.path.join(ref_dir, f"{key}.png")
                        if os.path.isfile(fp):
                            os.remove(fp)
                elif ekey in REF_EXPR_MAP:
                    fp = os.path.join(ref_dir, f"{ekey}.png")
                    if os.path.isfile(fp):
                        os.remove(fp)
                else:
                    raise InvalidProject("無効な表情指定です")
                self.send_json({"ok": True, "expr": ekey})
                return

            if path == "/api/decompose_back_hair":
                api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                image_model = body.get("image_model") or "gemini-nano-banana-3"
                if not api_key:
                    raise InvalidProject("Gemini APIキーを入力してください")
                st = load_state()
                lid = body["id"]
                layer = next((l for l in st["layers"] if l["id"] == lid), None)
                if not layer:
                    self.send_json({"ok": False, "error": "レイヤーが見つかりません"}, 404)
                    return
                if not st.get("source_exists") or not os.path.isfile(os.path.join(PROJ_DIR, "source.png")):
                    raise InvalidProject("先にイラストをアップロードしてください")

                resolution = body.get("resolution") or st.get("resolution", "orig")
                smart_res = body.get("smart_res", st.get("smart_res", True))
                api_resolution = layer.get("api_resolution", "inherit")
                if api_resolution == "inherit":
                    api_resolution = body.get("api_resolution", st.get("api_resolution", "auto"))

                import cv2
                bg_hex = st.get("chroma_key_hex", "#00FF00")
                bg_rgb = np.array(hex_to_rgb(bg_hex), dtype=np.uint8)
                tw, th = get_target_canvas_size(st, resolution)
                crop_key = layer.get("crop_source", "head_crop")
                crop_settings = st.get("recommended_crops", {}).get(crop_key) or st.get("recommended_crops", {}).get("head_crop")
                full_bg = load_chroma_background(PROJ_DIR, bg_hex)
                fw, fh = full_bg.size
                bg_arr = np.array(full_bg)

                # Erase already-generated front bangs, side locks & hair accessories from the reference image
                # so the image model cannot copy front bangs onto the back-hair layer!
                front_hair = np.zeros((fh, fw), dtype=np.uint8)
                face_rgba = None
                for l in st.get("layers", []):
                    if l["id"] == lid:
                        break
                    lid_raw = l.get("id") or ""
                    lid_low = lid_raw.lower()
                    jp_low = (l.get("name_jp") or "").lower()
                    lp = os.path.join(PARTS_OUT_DIR, f"{lid_raw}.png")
                    if not os.path.isfile(lp):
                        continue
                    if "face_base" in lid_low or "顔ベース" in jp_low:
                        face_rgba = np.array(Image.open(lp).convert("RGBA").resize((fw, fh)))
                    elif any(k in lid_low or k in jp_low for k in [
                        "bang", "前髪", "sidelock", "side_hair", "横髪",
                        "hairpin", "ヘアピン", "hairbow", "前髪飾り", "hair_hl", "髪ハイライト",
                    ]):
                        m = np.array(Image.open(lp).convert("RGBA").resize((fw, fh)))[:, :, 3]
                        front_hair = np.maximum(front_hair, (m > 15).astype(np.uint8))

                if front_hair.sum() > 50:
                    front_dil = cv2.dilate(front_hair, np.ones((9, 9), np.uint8), iterations=1) > 0
                    bg_arr[front_dil] = bg_rgb
                    if face_rgba is not None:
                        fa = face_rgba[:, :, 3:4].astype(np.float32) / 255.0
                        pm = front_dil & (face_rgba[:, :, 3] > 10)
                        bg_arr[pm] = (face_rgba[pm, :3] * fa[pm] + bg_arr[pm] * (1.0 - fa[pm])).astype(np.uint8)
                    full_bg = Image.fromarray(bg_arr, "RGB")

                if crop_settings:
                    ref_box = compute_crop_box(crop_settings, *full_bg.size)
                    ref_img = crop_reference(full_bg, ref_box, bg_hex)
                    box = compute_crop_box(crop_settings, tw, th)
                    aspect, frame = "1:1", None
                else:
                    ref_img, aspect, frame = pad_to_model_aspect(full_bg, hex_to_rgb(bg_hex))
                    box = None

                ref_img.save(os.path.join(RAW_OUT_DIR, f"{lid}_ref_nobangs.png"))

                api_size = "1K"
                img_cfg = {"aspectRatio": aspect, "imageSize": api_size}
                inpaint = layer.get("inpaint_instruction", "Complete a smooth continuous shaded back-of-head hair silhouette behind the face and neck.")
                nobangs_prompt = (
                    f"Generate a Live2D BACK-OF-HEAD hair base layer that sits BEHIND the character's face, ears, and neck.\n"
                    f"NOTICE: All front bangs and cheek side locks have ALREADY been removed from the reference image.\n\n"
                    f"STRICT RULES:\n"
                    f"1. EXACT POSITION LOCK: Keep the exact same head position, scale, and framing as the reference image. Do NOT recenter or resize.\n"
                    f"2. MATCH HAIR COLOR & STYLE: Match the exact hair color, shading, and anime lineart style of the hair/twintails in the reference image.\n"
                    f"3. REAR HAIR ONLY (NO FRONT BANGS): Draw ONLY the smooth rounded rear-of-head hair dome (wrapping cleanly around the back of the head contour) and soft lower nape hair behind the neck. "
                    f"Do NOT draw any front bangs, forehead hair strands, hairpins, ribbons, twintails, or cheek-framing side locks.\n"
                    f"4. CLEAN CHROMA KEY: Completely remove the face, eyes, mouth, neck, body, clothes, twintails, and ribbons, replacing every other area with flat solid pure {bg_hex}.\n"
                    f"5. INTERIOR SHADING: {inpaint} Paint the area behind the face/forehead as a clean, smooth, softly shaded rear-hair interior with zero bang tips."
                )

                payload = {
                    "contents": [{
                        "parts": [
                            {"text": nobangs_prompt},
                            {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(ref_img)}},
                        ]
                    }],
                    "generationConfig": {
                        "temperature": 0.25,
                        "responseModalities": ["IMAGE"],
                        "imageConfig": img_cfg,
                    },
                }

                t0 = time.time()
                print(f"[BACK_HAIR] {lid} ({layer['name_jp']}) model={image_model} size={api_size} (no-bangs ref) ...", flush=True)
                candidate = request_gemini(api_key, image_model, payload, timeout=120, attempts=1)
                print(f"[BACK_HAIR] {lid} finished in {time.time() - t0:.1f}s", flush=True)
                imgs = []
                for p in (candidate.get("content") or {}).get("parts") or []:
                    inline = p.get("inlineData") or p.get("inline_data")
                    if inline and inline.get("data"):
                        try:
                            im = Image.open(BytesIO(base64.b64decode(inline["data"])))
                            im.load()
                            imgs.append(im)
                        except (OSError, ValueError):
                            pass

                if not imgs:
                    raise GeminiError("後ろ髪生成APIから画像が返されませんでした")

                chosen = imgs[0]
                chosen.save(os.path.join(RAW_OUT_DIR, f"{lid}.png"))
                preserve_alpha = (
                    chosen.mode == "RGBA"
                    and int(np.array(chosen)[:, :, 3].min()) < 245
                )
                out_rgba = process_generated_to_canvas(
                    chosen, tw, th, box, "normal", bg_hex,
                    preserve_alpha=preserve_alpha, frame=frame,
                )

                # Auto-align & scale back-hair if the model zoomed/centered it larger than the head bounds
                head_m = np.zeros((th, tw), dtype=bool)
                face_m = np.zeros((th, tw), dtype=bool)
                for l in st.get("layers", []):
                    if l["id"] == lid:
                        break
                    lid_raw = l.get("id") or ""
                    lid_low = lid_raw.lower()
                    jp_low = (l.get("name_jp") or "").lower()
                    lp = os.path.join(PARTS_OUT_DIR, f"{lid_raw}.png")
                    if not os.path.isfile(lp):
                        continue
                    if "face_base" in lid_low or "顔ベース" in jp_low:
                        m = np.array(Image.open(lp).convert("RGBA").resize((tw, th)))[:, :, 3] > 20
                        face_m |= m
                        head_m |= m
                    elif any(k in lid_low or k in jp_low for k in ["bang", "前髪"]):
                        m = np.array(Image.open(lp).convert("RGBA").resize((tw, th)))[:, :, 3] > 20
                        head_m |= m

                if head_m.sum() > 100:
                    hys, hxs = np.where(head_m)
                    head_x0, head_x1 = int(hxs.min()), int(hxs.max()) + 1
                    head_y0 = int(hys.min())
                    head_w = head_x1 - head_x0
                    if face_m.sum() > 100:
                        _, fxs = np.where(face_m)
                        anchor_cx = (int(fxs.min()) + int(fxs.max())) / 2.0
                    else:
                        anchor_cx = (head_x0 + head_x1) / 2.0

                    o_arr = np.array(out_rgba)
                    bys, bxs = np.where(o_arr[:, :, 3] > 10)
                    if len(bxs) > 0:
                        gx0, gy0, gx1, gy1 = int(bxs.min()), int(bys.min()), int(bxs.max()) + 1, int(bys.max()) + 1
                        gw, gh = gx1 - gx0, gy1 - gy0
                        if gw > head_w * 1.15 or gw < head_w * 0.75 or abs((gx0 + gx1) / 2.0 - anchor_cx) > head_w * 0.15:
                            target_w = int(round(head_w * 0.98))
                            sc = target_w / max(1, gw)
                            nw = max(1, int(round(gw * sc)))
                            nh = max(1, int(round(gh * sc)))
                            fitted = out_rgba.crop((gx0, gy0, gx1, gy1)).resize((nw, nh), Image.Resampling.LANCZOS)
                            canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
                            px = int(round(anchor_cx - nw / 2.0))
                            py = max(0, head_y0 + int(round(nh * 0.03)))
                            canvas.paste(fitted, (px, py), fitted)
                            out_rgba = canvas

                out_rgba.save(os.path.join(PARTS_OUT_DIR, f"{lid}.png"))
                PREVIEW_CACHE.pop(lid, None)
                self.send_json({
                    "ok": True,
                    "id": lid,
                    "api_size": api_size,
                    "had_front_mask": bool(front_hair.sum() > 50),
                })
                return

            if path == "/api/upload_part_image":
                st = load_state()
                lid = body["id"]
                auto_key = bool(body.get("auto_key", True))
                layer = next((l for l in st["layers"] if l["id"] == lid), None)
                if not layer:
                    self.send_json({"ok": False, "error": "レイヤーが見つかりません"}, 404)
                    return

                img_bytes = decode_data_url(body["data_url"])
                img = Image.open(BytesIO(img_bytes))
                w, h = st["width"], st["height"]
                bg_hex = st.get("chroma_key_hex", "#00FF00")
                blend = layer.get("blend_mode", "normal")
                crop_key = layer.get("crop_source", "full_body")

                box = None
                if crop_key in st.get("recommended_crops", {}):
                    # If uploaded image is square-ish, map it back to the crop box
                    if abs(img.size[0] - img.size[1]) / max(img.size) < 0.15:
                        box = compute_crop_box(st["recommended_crops"][crop_key], w, h)

                has_alpha = blend == "normal" and img.convert("RGBA").getchannel("A").getextrema()[0] < 255
                if auto_key and not has_alpha:
                    out_rgba = process_generated_to_canvas(img.convert("RGB"), w, h, box, blend, bg_hex)
                else:
                    rgba = img.convert("RGBA")
                    if box is not None:
                        x0, y0, size = box
                        rgba = rgba.resize((size, size), Image.Resampling.LANCZOS)
                        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                        canvas.paste(rgba, (x0, y0))
                        out_rgba = canvas
                    else:
                        out_rgba = rgba.resize((w, h), Image.Resampling.LANCZOS)

                out_rgba.save(os.path.join(PARTS_OUT_DIR, f"{lid}.png"))
                self.send_json({"ok": True, "id": lid})
                return

            if path == "/api/composite":
                st = load_state()
                if not st.get("source_exists"):
                    self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                    return
                comp = render_preview(st)
                comp.save(os.path.join(PROJ_DIR, "composite.png"), compress_level=1)
                self.send_json({"ok": True})
                return

            self.send_json({"ok": False, "error": "不明な操作です"}, 404)
        except SafetyBlockError as e:
            self.send_json({"ok": False, "error": str(e)}, 422)
        except GeminiError as e:
            self.send_json({"ok": False, "error": str(e)}, 502)
        except InvalidProject as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            self.send_json({"ok": False, "error": "処理中にエラーが発生しました"}, 500)


def process_generated_to_canvas(image: Image.Image, w: int, h: int, box, blend: str, bg_hex: str,
                                preserve_alpha=False, frame=None) -> Image.Image:
    size = (box[2], box[2]) if box else (w, h)
    pixels = resize_generated_image(image, size, frame)
    if preserve_alpha:
        part_img = pixels
    else:
        resized = np.array(pixels)
        if blend == "multiply":
            rgba_arr = white_bg_shadow_to_rgba(resized)
        elif blend in ("add", "screen"):
            rgba_arr = black_bg_highlight_to_rgba(resized)
        else:
            rgba_arr = chroma_key_to_rgba(resized, bg_hex)
        part_img = Image.fromarray(rgba_arr, "RGBA")
    if box is not None:
        x0, y0, size = box
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        canvas.paste(part_img, (x0, y0))
        return canvas
    return part_img


def main():
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"==================================================")
    print(f" Live2D パーツ分け & PSD書き出し GUI 起動中")
    print(f" URL: {url}")
    print(f" 終了するには Ctrl+C を押してください")
    print(f"==================================================")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nサーバーを終了しました。")
    finally:
        if CURRENT_BATCH and CURRENT_BATCH.running:
            CURRENT_BATCH.stop_event.set()


if __name__ == "__main__":
    main()

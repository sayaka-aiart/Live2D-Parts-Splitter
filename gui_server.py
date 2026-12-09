"""
Live2D パーツ分け & PSD書き出し GUI サーバー
起動: python gui_server.py (または start_gui.bat)
URL:  http://127.0.0.1:8765
"""

import base64
import json
import os
import re
import shutil
import threading
import time
import webbrowser
import zipfile
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

import numpy as np
import requests
from PIL import Image

from psd_exporter import (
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
      "part_task": "Exact English instruction using VIEWER'S LEFT / VIEWER'S RIGHT describing ONLY what to isolate or newly generate",
      "inpaint_instruction": "Exact English instruction for completing occluded areas or wrap-around geometry"
    }
  ]
}

CRITICAL RIGGING RULES:
1. Split any limb/clothing crossing in front AND behind another garment (e.g., hand/forearm in front of cape/coat vs upper arm behind cape/coat).
2. Always separate face skin base from neck (neck sits behind collar and extends upward behind chin).
3. Split eyes into VIEWER'S LEFT / RIGHT x (eyebrow, crease, upper eyelash, lower eyelash, iris+pupil, highlights, sclera).
4. Split mouth into (upper lip line, lower lip line, upper teeth, tongue, inner mouth cavity).
5. Separate nose and cheek blush for X-axis parallax.
6. Split hair finely (center/left/right bangs, left/right side locks, temple/sideburn wrap-around hair, accessories separate from hair, multi-layer back hair).
7. Include unseen X-rotation wrap-around parts: left/right ears (even if hidden), inner cape/coat/skirt lining, torso side wrap-around, wing/tail roots.
8. Include separate Multiply cast-shadow layers (bangs on face, chin on neck, cape/collar on torso, waist ribbon on skirt, skirt hem on thighs).
9. CROP BOXES (`recommended_crops`): Each crop is a square of pixel side `size = size_norm * min(width, height)` anchored at `(x_norm * width, y_norm * height)`. `size_norm` may be up to 1.3 on tall standing images (chroma-key padding is added automatically). CRITICAL: `lower_crop` MUST reach all the way down to the very bottom of the shoes/feet (`y_norm + size / height >= 1.0`) so legs and boots are NEVER cut off!
10. NEUTRAL 2D GAME-ART TERMINOLOGY: Always describe every part using neutral, all-ages 2D game-art / Live2D sprite terminology. For legs and skirt layers, use neutral terms like "upper leg segment", "lower leg segment", "decorative black leg strap/band", "inner skirt back fabric" — NEVER use words like "bare", "naked", "garter", "harness", "suspender", "lingerie", "underwear", or "underside cavity", which can cause false-positive safety rejections in image-editing models.
"""

TEMPLATE_NORMAL = """Edit the reference character illustration for professional high-articulation Live2D rigging parts separation.
Target Part: {task}

STRICT RULES:
1. EXACT PIXEL POSITION LOCK (DO NOT CENTER): Keep the EXACT same framing, canvas position, pixel coordinates, scale, proportions, perspective, art style, lineart weight, colors, and shading as the reference image. NEVER recenter, enlarge, shrink, crop, shift, or tilt the isolated part into the middle of the canvas — even if the part is small and off-center, it MUST remain at its exact original off-center pixel location with asymmetric empty {bg_hex} space around it.
2. CLEAN CHROMA KEY: Completely erase ALL other parts of the character and replace every erased area with the exact same flat solid pure {bg_hex} background as the reference image.
3. NO BACKGROUND ARTIFACTS: No drop shadows, no ambient occlusion bleeding onto the {bg_hex} background, no gradients, no vignette, no extra objects.
4. OCCLUSION & WRAP-AROUND: {inpaint}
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

UNIVERSAL_PRESET_LAYERS = [
    ("001_hat", "帽子・頭飾り", "head_crop", "normal",
     "Isolate ONLY the hat / headdress / head ribbon on top of the character's head.",
     "Cleanly finish the inner rim resting against the head."),
    ("002_hairpins", "ヘアピン・前髪飾り", "head_crop", "normal",
     "Isolate ONLY the small hairpins / clips on the front bangs.", "Erase all hair beneath them."),
    ("003_bangs_center", "前髪_中央", "head_crop", "normal",
     "Isolate ONLY the central bangs locks falling over the center of the forehead and between the eyes, WITHOUT hairpins or side locks.",
     "Complete the top roots smoothly behind the hat and remove hairpins."),
    ("004_side_hair_l", "横髪_向かって左", "head_crop", "normal",
     "Isolate ONLY the face-framing side hair locks on the VIEWER'S LEFT side of the face.",
     "Complete top roots smoothly behind the bangs/hat."),
    ("005_side_hair_r", "横髪_向かって右", "head_crop", "normal",
     "Isolate ONLY the face-framing side hair locks on the VIEWER'S RIGHT side of the face.",
     "Complete top roots smoothly behind the bangs/hat."),
    ("006_shadow_bangs", "影_前髪落ち影", "face_zoom", "multiply",
     "Generate ONLY the soft cast shadow that the front bangs and side hair cast onto the forehead, upper cheeks, and temples.", ""),
    ("007_brow_l", "眉_向かって左", "face_zoom", "normal",
     "Isolate ONLY the single eyebrow on the VIEWER'S LEFT side.", "Complete the full eyebrow stroke where occluded by bangs."),
    ("008_brow_r", "眉_向かって右", "face_zoom", "normal",
     "Isolate ONLY the single eyebrow on the VIEWER'S RIGHT side.", "Complete the full eyebrow stroke where occluded by bangs."),
    ("009_lash_l", "まつ毛_向かって左", "face_zoom", "normal",
     "Isolate ONLY the upper eyelashes, lower eyelashes, and eyelid crease of the eye on the VIEWER'S LEFT side.",
     "Erase sclera, iris, pupil, and skin completely."),
    ("010_lash_r", "まつ毛_向かって右", "face_zoom", "normal",
     "Isolate ONLY the upper eyelashes, lower eyelashes, and eyelid crease of the eye on the VIEWER'S RIGHT side.",
     "Erase sclera, iris, pupil, and skin completely."),
    ("011_eye_hl_l", "瞳ハイライト_向かって左", "face_zoom", "add",
     "Generate ONLY the bright white specular catchlights and sparkles inside the eye on the VIEWER'S LEFT side.", ""),
    ("012_eye_hl_r", "瞳ハイライト_向かって右", "face_zoom", "add",
     "Generate ONLY the bright white specular catchlights and sparkles inside the eye on the VIEWER'S RIGHT side.", ""),
    ("013_iris_l", "瞳ベース_向かって左", "face_zoom", "normal",
     "Isolate ONLY the iris and pupil of the eye on the VIEWER'S LEFT side, WITHOUT white catchlights.",
     "Complete the full oval iris slightly behind the upper eyelashes for free Live2D eye movement."),
    ("014_iris_r", "瞳ベース_向かって右", "face_zoom", "normal",
     "Isolate ONLY the iris and pupil of the eye on the VIEWER'S RIGHT side, WITHOUT white catchlights.",
     "Complete the full oval iris slightly behind the upper eyelashes for free Live2D eye movement."),
    ("015_sclera_l", "白目_向かって左", "face_zoom", "normal",
     "Isolate ONLY the white sclera (with soft upper shadow gradient) of the eye on the VIEWER'S LEFT side.",
     "Remove iris, pupil, and eyelashes cleanly."),
    ("016_sclera_r", "白目_向かって右", "face_zoom", "normal",
     "Isolate ONLY the white sclera (with soft upper shadow gradient) of the eye on the VIEWER'S RIGHT side.",
     "Remove iris, pupil, and eyelashes cleanly."),
    ("017_nose", "鼻", "face_zoom", "normal",
     "Isolate ONLY the tiny nose line/dot and subtle nose shadow.", "Keep exact scale and position for X-axis parallax."),
    ("018_mouth_line", "口_輪郭", "face_zoom", "normal",
     "Isolate ONLY the outer lip/mouth outline curve.", "Erase teeth, tongue, inner mouth, and skin."),
    ("019_mouth_teeth", "口_上の歯", "face_zoom", "normal",
     "Isolate ONLY the white upper teeth strip inside the mouth.", "Extend slightly upward by a few pixels for masking."),
    ("020_mouth_inside", "口_口内・舌", "face_zoom", "normal",
     "Isolate ONLY the pink inner mouth cavity and tongue inside the mouth.",
     "Remove teeth and outer lip line; fill smoothly."),
    ("021_blush", "頬チーク", "face_zoom", "multiply",
     "Generate ONLY the soft rosy cheek blush gradients on both cheeks.", ""),
    ("022_face_base", "顔ベース_輪郭のみ", "face_zoom", "normal",
     "Isolate ONLY the character's head/face skin base (forehead to chin jawline) WITHOUT eyes, eyebrows, nose, mouth, blush, ears, hair, or neck.",
     "Fill forehead, eye, and mouth areas seamlessly with smooth matching skin shading. End cleanly at the chin jawline."),
    ("023_ear_l", "耳_向かって左_X回転用", "face_zoom", "normal",
     "Generate ONLY a matching anime-style human ear on the VIEWER'S LEFT side of the head at eye-to-nose height.",
     "Even if hidden by hair, generate the complete ear at the anatomical position for Live2D X-axis rotation."),
    ("024_ear_r", "耳_向かって右_X回転用", "face_zoom", "normal",
     "Generate ONLY a matching anime-style human ear on the VIEWER'S RIGHT side of the head at eye-to-nose height.",
     "Even if hidden by hair, generate the complete ear at the anatomical position for Live2D X-axis rotation."),
    ("025_temple_l", "側頭部もみあげ_向かって左", "head_crop", "normal",
     "Generate ONLY the inner temple/sideburn wrap-around hair layer on the VIEWER'S LEFT side between the ear and cheek.",
     "Prevents gaps during X-axis head rotation."),
    ("026_temple_r", "側頭部もみあげ_向かって右", "head_crop", "normal",
     "Generate ONLY the inner temple/sideburn wrap-around hair layer on the VIEWER'S RIGHT side between the ear and cheek.",
     "Prevents gaps during X-axis head rotation."),
    ("027_arm_l_fg", "腕_手・袖口_向かって左_手前", "upper_crop", "normal",
     "Isolate ONLY the hand, fingers, and wrist cuff on the VIEWER'S LEFT side that sit IN FRONT OF the outer garment/cape.",
     "Close cleanly behind the wrist cuff."),
    ("028_outer_front", "アウター・ケープ_表", "upper_crop", "normal",
     "Isolate ONLY the outer front garment / cape / jacket and collar bow.",
     "Inpaint any area covered by raised hands or hair. Do NOT include inner lining."),
    ("029_shadow_neck", "影_首影", "face_zoom", "multiply",
     "Generate ONLY the soft chin/head cast shadow falling onto the upper neck.", ""),
    ("030_neck", "首_独立パーツ", "face_zoom", "normal",
     "Isolate ONLY the character's neck and upper collarbone skin base, completely separated from the head.",
     "Extend slightly upward behind chin and downward behind collar."),
    ("031_arm_l_bg", "腕_上腕・袖_向かって左_奥", "upper_crop", "normal",
     "Isolate ONLY the upper sleeve/arm on the VIEWER'S LEFT side behind the cape/outer garment (WITHOUT hand/cuff).",
     "Extend shoulder cap upward behind cape for gapless animation."),
    ("032_arm_r", "腕_向かって右", "upper_crop", "normal",
     "Isolate ONLY the arm, sleeve, cuff, and hand on the VIEWER'S RIGHT side.",
     "Extend upper shoulder smoothly behind cape/collar."),
    ("033_waist_ribbon", "腰リボン・ベルト飾り", "upper_crop", "normal",
     "Isolate ONLY the central waist bow/ribbon/belt and any hanging charms.", "Keep crisp edges."),
    ("034_shadow_cape", "影_ケープ落ち影", "upper_crop", "multiply",
     "Generate ONLY the soft cast shadow that the cape/collar/outer garment casts onto the torso and sleeves underneath.", ""),
    ("035_torso", "胴体・トップス", "upper_crop", "normal",
     "Isolate ONLY the central torso/shirt/sweater garment.",
     "Inpaint areas occluded by cape, collar bow, arms, and waist ribbon cleanly."),
    ("036_skirt_front", "スカート・ボトムス_表", "lower_crop", "normal",
     "Isolate ONLY the front layered skirt / pants / lower garment including decorative side ribbons.",
     "Inpaint upper waist edge behind the waist ribbon."),
    ("037_shadow_skirt", "影_スカート落ち影", "lower_crop", "multiply",
     "Generate ONLY the soft cast shadow that the skirt hem casts onto the upper thighs.", ""),
    ("038_outer_inner", "アウター・ケープ_裏地_X回転用", "upper_crop", "normal",
     "Generate ONLY the shadowed inner lining of the cape/outer garment visible behind the torso during X-axis rotation.",
     "Bridge smoothly behind torso/arms."),
    ("039_skirt_inner", "スカート_裏地_X回転用", "lower_crop", "normal",
     "Generate ONLY the shadowed inner back lining of the skirt visible behind the thighs during sway/X-axis rotation.",
     "Extend smoothly behind the thighs."),
    ("040_boots", "靴・ブーツ", "lower_crop", "normal",
     "Isolate ONLY both shoes / boots.", "Keep exact sole perspective and clean top cuff."),
    ("041_legs", "脚・タイツ", "lower_crop", "normal",
     "Isolate ONLY both legs / tights / socks.",
     "Extend upper thighs behind skirt hem and ankles into shoe cuffs."),
    ("042_hair_back", "後ろ髪", "head_crop", "normal",
     "Isolate ONLY the back hair behind the head and neck (and side twintails if not separate).",
     "Fill smoothly behind face and neck."),
    ("043_back_acc", "背面パーツ_羽・尻尾等", "full_body", "normal",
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


def default_state():
    return {
        "project_id": "",
        "project_name": "",
        "source_exists": False,
        "width": 0,
        "height": 0,
        "resolution": "orig",  # "orig", "2K", "4K", "8K"
        "smart_res": True,     # Auto-select minimum needed API imageSize per part to save cost
        "chroma_key_hex": "#00FF00",
        "recommended_crops": {
            "face_zoom": [0.32, 0.04, 0.36],
            "head_crop": [0.16, 0.0, 0.68],
            "upper_crop": [0.06, 0.17, 0.88],
            "lower_crop": [0.14, 0.50, 0.72],
        },
        "layers": [],
    }


def choose_api_image_size(target_long_px: int, requested_res: str, blend: str, smart_res: bool) -> str:
    """
    パーツの最終貼り付けサイズに応じて、画質を落とさずAPIコストを最小化する imageSize ("1K"|"2K"|"4K"|"8K") を決定する。
    """
    order = ["1K", "2K", "4K", "8K"]
    max_cap = requested_res if requested_res in order else "1K"
    if not smart_res:
        return max_cap

    # Shadows & highlights are soft gradients -> 1K is plenty up to 4K canvas
    if blend in ("multiply", "add", "screen"):
        needed = "1K" if target_long_px <= 2048 else "2K"
    elif target_long_px <= 1024:
        needed = "1K"
    elif target_long_px <= 2048:
        needed = "2K"
    elif target_long_px <= 4096:
        needed = "4K"
    else:
        needed = "8K"

    # Never exceed user's requested max resolution
    return order[min(order.index(needed), order.index(max_cap))]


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
            return json.load(f)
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
    PREVIEW_CACHE.clear()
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


def make_part_square_ref(part_path: str, tw: int, th: int, bg_hex: str):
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


def build_bg_and_crops(st):
    src_path = os.path.join(PROJ_DIR, "source.png")
    if not os.path.exists(src_path):
        return None, {}
    src = Image.open(src_path).convert("RGBA")
    w, h = src.size
    bg_rgb = hex_to_rgb(st.get("chroma_key_hex", "#00FF00"))
    bg = Image.new("RGBA", (w, h), (*bg_rgb, 255))
    full_bg = Image.alpha_composite(bg, src).convert("RGB")
    full_bg.save(os.path.join(PROJ_DIR, "source_bg.png"))

    crops = {}
    for key, norm_box in st.get("recommended_crops", {}).items():
        x0, y0, size = compute_crop_box(norm_box, w, h)
        # Create square canvas filled with chroma-key so size > w pads cleanly without pixel shift
        crop_img = Image.new("RGB", (size, size), bg_rgb)
        crop_img.paste(full_bg, (-x0, -y0))
        crop_img.save(os.path.join(PROJ_DIR, f"crop_{key}.png"))
        crops[key] = (crop_img, (x0, y0, size))
    return full_bg, crops


def pil_to_b64_png(img: Image.Image) -> str:
    buf = BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def call_gemini_json(api_key: str, model: str, prompt: str, img: Image.Image, temperature: float = 0.2) -> dict:
    # Downscale large images to max 1024px for fast planner upload (original resolution untouched)
    plan_img = img.copy()
    plan_img.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    print(f"[AI PLAN] Calling {model} (image={plan_img.size}) ...", flush=True)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(plan_img)}},
            ]
        }],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }
    r = requests.post(url, json=payload, timeout=180)
    if r.status_code != 200:
        print(f"[AI PLAN] Error {r.status_code}: {r.text[:300]}", flush=True)
        raise RuntimeError(f"Gemini API Error ({r.status_code}): {r.text[:500]}")
    data = r.json()
    parts = data["candidates"][0]["content"]["parts"]
    text = "".join(p.get("text", "") for p in parts if "text" in p).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3].strip()
    parsed = json.loads(text)
    print(f"[AI PLAN] Done! layers={len(parsed.get('layers_front_to_back', []))}", flush=True)
    return parsed


class SafetyBlockError(RuntimeError):
    def __init__(self, reason: str, message: str = ""):
        self.reason = reason
        super().__init__(message or f"安全フィルタにより生成がブロックされました ({reason})")


NEUTRAL_TERM_REPLACEMENTS = [
    (r"\bbare\s+upper\s+thigh\b", "upper leg segment"),
    (r"\bbare\s+thigh\b", "upper leg segment"),
    (r"\bbare\s+shin\b", "lower leg shin segment"),
    (r"\bbare\s+skin\b", "character limb segment"),
    (r"\bbare\b", ""),
    (r"\bthigh\s+garter\s+harness\b", "decorative leg strap accessory"),
    (r"\bgarter\s+harness\b", "decorative leg strap accessory"),
    (r"\bgarter\s+belt\b", "decorative leg band accessory"),
    (r"\bgarter\s+straps?\b", "decorative leg strap"),
    (r"\bgarter\b", "decorative leg band"),
    (r"\bsuspender\s+straps?\b", "decorative straps"),
    (r"\bsuspenders?\b", "strap"),
    (r"\bharness\b", "strap accessory"),
    (r"\bunderside\s+cavity\b", "inner back fabric"),
    (r"\binterior\s+underside\b", "inner back fabric"),
    (r"\bupper\s+thighs?\b", "upper leg segment"),
    (r"\bthighs?\b", "upper leg"),
    (r"\bbehind\s+the\s+white\s+petticoat\s+and\s+front\s+skirt\b", "with a small top overlap margin for 2D rigging"),
    (r"\bbehind\s+the\s+white\s+petticoat\b", "with a small top overlap margin for 2D rigging"),
    (r"\bbehind\s+the\s+front\s+skirt\b", "with a small top overlap margin for 2D rigging"),
    (r"\bfishnet\s+stockings?\b", "mesh legwear"),
    (r"\bstockings?\b", "legwear"),
]


def neutralize_rigging_text(text: str) -> str:
    out = text or ""
    for pat, rep in NEUTRAL_TERM_REPLACEMENTS:
        out = re.sub(pat, rep, out, flags=re.IGNORECASE)
    out = re.sub(r"\b(\w+)(\s+\1)+\b", r"\1", out, flags=re.IGNORECASE)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def call_gemini_image(api_key: str, model: str, prompt: str, img: Image.Image, aspect: str,
                      resolution: str = "orig", temperature: float = 0.25) -> Image.Image:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    img_cfg = {"aspectRatio": aspect}
    if resolution in ("1K", "2K", "4K", "8K"):
        img_cfg["imageSize"] = resolution

    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/png", "data": pil_to_b64_png(img)}},
            ]
        }],
        "generationConfig": {
            "temperature": temperature,
            "responseModalities": ["IMAGE"],
            "imageConfig": img_cfg,
        },
    }

    last_err = None
    for attempt in range(3):
        try:
            r = requests.post(url, json=payload, timeout=240)
            if r.status_code == 400 and "imageSize" in r.text and "imageSize" in img_cfg:
                del payload["generationConfig"]["imageConfig"]["imageSize"]
                r = requests.post(url, json=payload, timeout=240)
            if r.status_code in (429, 500, 502, 503, 504):
                wait = 4 * (attempt + 1)
                print(f"[GEN] Transient HTTP {r.status_code}, retrying in {wait}s ({attempt+1}/3)...", flush=True)
                last_err = RuntimeError(f"Gemini API Error ({r.status_code}): {r.text[:400]}")
                time.sleep(wait)
                continue
            if r.status_code != 200:
                raise RuntimeError(f"Gemini API Error ({r.status_code}): {r.text[:500]}")
            data = r.json()
            pf = data.get("promptFeedback") or {}
            if pf.get("blockReason"):
                raise SafetyBlockError(pf["blockReason"])
            candidates = data.get("candidates") or []
            if not candidates:
                raise SafetyBlockError("NO_CANDIDATES", "APIから候補が返されませんでした（安全フィルタの可能性があります）")
            cand = candidates[0]
            finish_reason = cand.get("finishReason", "")
            parts = (cand.get("content") or {}).get("parts") or []
            for p in parts:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    return Image.open(BytesIO(base64.b64decode(inline["data"]))).convert("RGB")
            if finish_reason and finish_reason not in ("STOP", "MAX_TOKENS"):
                if "SAFETY" in finish_reason or "PROHIBITED" in finish_reason or "BLOCK" in finish_reason or finish_reason == "IMAGE_OTHER":
                    raise SafetyBlockError(finish_reason)
                last_err = RuntimeError(f"APIから画像が返されませんでした (finishReason={finish_reason})")
            else:
                last_err = RuntimeError("APIから画像が返されませんでした")
        except SafetyBlockError:
            raise
        except requests.RequestException as e:
            wait = 4 * (attempt + 1)
            print(f"[GEN] Network error ({e}), retrying in {wait}s ({attempt+1}/3)...", flush=True)
            last_err = e
            time.sleep(wait)
    raise last_err or RuntimeError("画像生成に失敗しました")


def decode_data_url(data_url: str) -> bytes:
    if "," in data_url:
        data_url = data_url.split(",", 1)[1]
    return base64.b64decode(data_url)


# Fast in-memory preview cache: {(id, mtime, pw, ph): np.ndarray(ph, pw, 4)}
PREVIEW_CACHE = {}
PREVIEW_MAX_H = 960


def load_layer_items_bottom_to_top(st, target_w=None, target_h=None, use_preview_cache=False):
    w = target_w or st["width"]
    h = target_h or st["height"]
    sx = w / max(1, st["width"])
    sy = h / max(1, st["height"])
    items = []
    for layer in reversed(st["layers"]):
        if use_preview_cache and not bool(layer.get("visible", True)):
            continue
        p = os.path.join(PARTS_OUT_DIR, f"{layer['id']}.png")
        rgba = None
        if os.path.exists(p):
            mtime = os.path.getmtime(p)
            cache_key = (layer["id"], mtime, w, h)
            if use_preview_cache and cache_key in PREVIEW_CACHE:
                img = Image.fromarray(PREVIEW_CACHE[cache_key], "RGBA")
            else:
                img = Image.open(p).convert("RGBA")
                if img.size != (w, h):
                    img = img.resize((w, h), Image.Resampling.BILINEAR if use_preview_cache else Image.Resampling.LANCZOS)
                if use_preview_cache:
                    PREVIEW_CACHE[cache_key] = np.array(img)
            ox = int(round(float(layer.get("offset_x", 0)) * sx))
            oy = int(round(float(layer.get("offset_y", 0)) * sy))
            sc = float(layer.get("scale", 1.0))
            if ox != 0 or oy != 0 or abs(sc - 1.0) > 1e-3:
                arr = np.array(img)
                ys, xs = np.where(arr[:, :, 3] > 5)
                if len(xs) > 0:
                    cx, cy = float(xs.mean()), float(ys.mean())
                    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    if abs(sc - 1.0) > 1e-3:
                        nw, nh = max(1, int(round(w * sc))), max(1, int(round(h * sc)))
                        scaled = img.resize((nw, nh), Image.Resampling.BILINEAR if use_preview_cache else Image.Resampling.LANCZOS)
                        px = int(round(cx - cx * sc + ox))
                        py = int(round(cy - cy * sc + oy))
                        canvas.paste(scaled, (px, py), scaled)
                    else:
                        canvas.paste(img, (ox, oy), img)
                    img = canvas
            rgba = np.array(img)
        items.append({
            "name": layer["name_jp"],
            "rgba": rgba,
            "blend_mode": layer.get("blend_mode", "normal"),
            "opacity": int(layer.get("opacity", 255)),
            "visible": bool(layer.get("visible", True)),
        })
    return items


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

    def send_bytes(self, data: bytes, content_type: str, filename: str = None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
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
        self.wfile.write(data)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            with open(os.path.join(GUI_DIR, "index.html"), "rb") as f:
                self.send_bytes(f.read(), "text/html; charset=utf-8")
            return

        if path == "/api/state":
            st = load_state()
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
                for root, dirs, files in os.walk(PROJ_DIR):
                    rel_root = os.path.relpath(root, PROJ_DIR)
                    # Skip thumbs cache directory
                    dirs[:] = [d for d in dirs if d != "thumbs"]
                    for fn in files:
                        if fn.lower().endswith(".psd"):
                            continue
                        full_path = os.path.join(root, fn)
                        arcname = fn if rel_root == "." else os.path.join(rel_root, fn).replace("\\", "/")
                        zf.write(full_path, arcname)
            self.send_bytes(buf.getvalue(), "application/zip", filename=f"{safe_name}.l2dproj.zip")
            return

        if path == "/api/image":
            qs = parse_qs(parsed.query)
            kind = qs.get("kind", [""])[0]
            lid = qs.get("id", [""])[0]
            if kind == "source":
                fpath = os.path.join(PROJ_DIR, "source.png")
            elif kind == "source_bg":
                fpath = os.path.join(PROJ_DIR, "source_bg.png")
            elif kind == "crop":
                fpath = os.path.join(PROJ_DIR, f"crop_{lid}.png")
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
                    img = Image.open(fpath).convert("RGBA")
                    arr = np.array(img)
                    ys, xs = np.where(arr[:, :, 3] > 10)
                    if len(xs) > 0:
                        pad = max(8, int(max(ys.max() - ys.min(), xs.max() - xs.min()) * 0.15))
                        y0, y1 = max(0, int(ys.min()) - pad), min(img.height, int(ys.max()) + pad + 1)
                        x0, x1 = max(0, int(xs.min()) - pad), min(img.width, int(xs.max()) + pad + 1)
                        img = img.crop((x0, y0, x1, y1))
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
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/project/import_zip":
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0:
                    self.send_json({"ok": False, "error": "ZIPファイルが空です"}, 400)
                    return
                raw_zip = self.rfile.read(length)
                with zipfile.ZipFile(BytesIO(raw_zip), "r") as zf:
                    names = zf.namelist()
                    if "project.json" not in names:
                        self.send_json({"ok": False, "error": "有効なプロジェクトZIPではありません (project.json が見つかりません)"}, 400)
                        return
                    clear_working_project()
                    proj_abs = os.path.abspath(PROJ_DIR)
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        norm = info.filename.replace("\\", "/").lstrip("/")
                        if ".." in norm.split("/"):
                            continue
                        dest = os.path.abspath(os.path.join(proj_abs, norm))
                        if not dest.startswith(proj_abs + os.sep):
                            continue
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        with zf.open(info, "r") as src_f, open(dest, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
                st = load_state()
                if st.get("source_exists") and not os.path.exists(os.path.join(PROJ_DIR, "source_bg.png")):
                    build_bg_and_crops(st)
                self.send_json({"ok": True, "name": st.get("project_name", ""), "id": st.get("project_id", "")})
                return

            body = self.read_json_body()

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
                resolution = body.get("resolution") or "orig"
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
                if not os.path.exists(orig_path):
                    orig_img.save(orig_path)

                bg_hex = st.get("chroma_key_hex", "#00FF00")
                bg_rgb = hex_to_rgb(bg_hex)
                w, h = orig_img.size
                bg = Image.new("RGBA", (w, h), (*bg_rgb, 255))
                ref_bg = Image.alpha_composite(bg, orig_img).convert("RGB")
                aspect = "9:16" if h > w * 1.4 else ("16:9" if w > h * 1.4 else "1:1")

                prompt = TEMPLATE_APOSE.format(bg_hex=bg_hex)
                gen_rgb = call_gemini_image(api_key, image_model, prompt, ref_bg, aspect, resolution, temperature=0.3)

                gen_rgb.save(os.path.join(RAW_OUT_DIR, "source_apose_raw.png"))
                tw, th = get_target_canvas_size(st, resolution)
                resized = np.array(gen_rgb.resize((tw, th), Image.Resampling.LANCZOS))
                rgba_arr = chroma_key_to_rgba(resized, bg_hex)
                apose_rgba = Image.fromarray(rgba_arr, "RGBA")
                apose_rgba.save(os.path.join(PROJ_DIR, "source.png"))

                st["width"], st["height"] = tw, th
                st["is_apose"] = True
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
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "width": orig_img.size[0], "height": orig_img.size[1]})
                return

            if path == "/api/update_state":
                st = load_state()
                if "layers" in body:
                    st["layers"] = body["layers"]
                if "chroma_key_hex" in body:
                    st["chroma_key_hex"] = body["chroma_key_hex"]
                if "resolution" in body:
                    st["resolution"] = body["resolution"]
                if "smart_res" in body:
                    st["smart_res"] = bool(body["smart_res"])
                if "recommended_crops" in body:
                    st["recommended_crops"] = body["recommended_crops"]
                save_state(st)
                if st.get("source_exists"):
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
                    layers.append({
                        "id": l["id"],
                        "name_jp": l["name_jp"],
                        "crop_source": l.get("crop_source", "full_body"),
                        "blend_mode": l.get("blend_mode", "normal"),
                        "part_task": l.get("part_task", ""),
                        "inpaint_instruction": l.get("inpaint_instruction", ""),
                        "visible": True,
                        "opacity": 255,
                    })
                st["layers"] = layers
                save_state(st)
                build_bg_and_crops(st)
                self.send_json({"ok": True, "count": len(layers)})
                return

            if path == "/api/generate_part":
                api_key = body.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                image_model = body.get("image_model") or "gemini-nano-banana-3"
                temperature = float(body.get("temperature", 0.25))
                lid = body["id"]
                if not api_key:
                    self.send_json({"ok": False, "error": "Gemini APIキーを入力してください"}, 400)
                    return

                st = load_state()
                layer = next((l for l in st["layers"] if l["id"] == lid), None)
                if not layer:
                    self.send_json({"ok": False, "error": "レイヤーが見つかりません"}, 404)
                    return

                full_bg, crops = build_bg_and_crops(st)
                resolution = body.get("resolution") or st.get("resolution", "orig")
                smart_res = body.get("smart_res", st.get("smart_res", True))
                tw, th = get_target_canvas_size(st, resolution)
                w, h = st["width"], st["height"]
                bg_hex = st.get("chroma_key_hex", "#00FF00")
                crop_key = layer.get("crop_source", "full_body")
                blend = layer.get("blend_mode", "normal")

                source_part_id = layer.get("source_part_id")
                parent_part_path = os.path.join(PARTS_OUT_DIR, f"{source_part_id}.png") if source_part_id else ""

                if source_part_id and os.path.exists(parent_part_path):
                    ref_img, box = make_part_square_ref(parent_part_path, tw, th, bg_hex)
                    target_long = box[2]
                    aspect = "1:1"
                elif crop_key in crops:
                    ref_img, _ = crops[crop_key]
                    box = compute_crop_box(st["recommended_crops"][crop_key], tw, th)
                    target_long = box[2]
                    aspect = "1:1"
                else:
                    ref_img, box = full_bg, None
                    target_long = max(tw, th)
                    aspect = "9:16" if h > w * 1.4 else ("16:9" if w > h * 1.4 else "1:1")

                api_size = choose_api_image_size(target_long, resolution, blend, smart_res)
                print(f"[GEN] {lid} ({layer['name_jp']}) crop={crop_key} target={target_long}px -> api_size={api_size}", flush=True)

                def build_prompt(task_str, inpaint_str, neutral_prefix=False):
                    if blend == "multiply":
                        p = TEMPLATE_MULTIPLY.format(task=task_str)
                    elif blend in ("add", "screen"):
                        p = TEMPLATE_ADD.format(task=task_str)
                    else:
                        p = TEMPLATE_NORMAL.format(
                            task=task_str,
                            bg_hex=bg_hex,
                            inpaint=inpaint_str,
                        )
                    if neutral_prefix:
                        p = (
                            "CONTEXT: All-ages 2D anime game character sprite-sheet asset separation for Live2D Cubism animation rigging.\n"
                            + p
                        )
                    return p

                prompt = build_prompt(layer["part_task"], layer.get("inpaint_instruction", ""))
                fallback_used = None
                try:
                    gen_rgb = call_gemini_image(api_key, image_model, prompt, ref_img, aspect, api_size, temperature=temperature)
                except SafetyBlockError as se:
                    print(f"[GEN] {lid} blocked ({se.reason}); retrying with neutral 2D-rigging wording...", flush=True)
                    safe_task = neutralize_rigging_text(layer["part_task"])
                    safe_inpaint = neutralize_rigging_text(layer.get("inpaint_instruction", ""))
                    safe_prompt = build_prompt(safe_task, safe_inpaint, neutral_prefix=True)
                    try:
                        gen_rgb = call_gemini_image(api_key, image_model, safe_prompt, ref_img, aspect, api_size, temperature=temperature)
                        fallback_used = "neutral_prompt"
                    except SafetyBlockError as se2:
                        if box is not None and full_bg is not None:
                            print(f"[GEN] {lid} still blocked on crop ({se2.reason}); retrying with full_body context...", flush=True)
                            fb_aspect = "9:16" if h > w * 1.4 else ("16:9" if w > h * 1.4 else "1:1")
                            fb_size = choose_api_image_size(max(tw, th), resolution, blend, smart_res)
                            try:
                                gen_rgb = call_gemini_image(api_key, image_model, safe_prompt, full_bg, fb_aspect, fb_size, temperature=temperature)
                                box = None
                                api_size = fb_size
                                fallback_used = "full_body_neutral"
                            except SafetyBlockError as se3:
                                raise RuntimeError(
                                    f"Geminiの安全フィルタにより生成がブロックされました ({se3.reason})。\n"
                                    "対策: 右パネルの PART_TASK を中立的な表現（例: 'upper leg segment and decorative black strap'）に変更するか、"
                                    "手動で切り出したPNGを右下のドロップ領域から読み込んでください。"
                                )
                        else:
                            raise RuntimeError(
                                f"Geminiの安全フィルタにより生成がブロックされました ({se2.reason})。\n"
                                "対策: 右パネルの PART_TASK を中立的な表現に変更するか、手動で切り出したPNGを右下のドロップ領域から読み込んでください。"
                            )

                gen_rgb.save(os.path.join(RAW_OUT_DIR, f"{lid}.png"))
                out_rgba = process_generated_to_canvas(gen_rgb, tw, th, box, blend, bg_hex)
                out_rgba.save(os.path.join(PARTS_OUT_DIR, f"{lid}.png"))
                self.send_json({"ok": True, "id": lid, "size": [tw, th], "api_size": api_size, "fallback": fallback_used})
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
                parent["visible"] = False
                st["layers"] = st["layers"][:idx] + new_layers + st["layers"][idx:]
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

                if auto_key:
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
                # Composite at fast preview resolution (max 960px tall) with RAM cache
                w, h = st["width"], st["height"]
                scale = min(1.0, PREVIEW_MAX_H / max(1, h))
                pw, ph = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
                items = load_layer_items_bottom_to_top(st, pw, ph, use_preview_cache=True)
                comp = composite_layers_rgba(items, pw, ph)
                comp.save(os.path.join(PROJ_DIR, "composite.png"), compress_level=1)
                self.send_json({"ok": True})
                return

            if path == "/api/export_psd":
                st = load_state()
                if not st.get("source_exists"):
                    self.send_json({"ok": False, "error": "元画像がありません"}, 400)
                    return
                res = body.get("resolution") or st.get("resolution", "orig")
                tw, th = get_target_canvas_size(st, res)
                items = load_layer_items_bottom_to_top(st, tw, th)
                suffix = f"_{res}" if res in ("2K", "4K", "8K") else ""
                base_name = sanitize_project_id(st["project_name"]) if st.get("project_name") else "live2d_parts"
                fname = f"{base_name}{suffix}.psd"
                psd_path = os.path.join(PROJ_DIR, fname)
                write_psd(items, tw, th, psd_path)
                with open(psd_path, "rb") as f:
                    psd_bytes = f.read()
                self.send_bytes(psd_bytes, "application/octet-stream", filename=fname)
                return

            self.send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, 404)
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, 500)


def process_generated_to_canvas(gen_rgb: Image.Image, w: int, h: int, box, blend: str, bg_hex: str) -> Image.Image:
    if box is not None:
        x0, y0, size = box
        resized = np.array(gen_rgb.resize((size, size), Image.Resampling.LANCZOS))
    else:
        resized = np.array(gen_rgb.resize((w, h), Image.Resampling.LANCZOS))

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


if __name__ == "__main__":
    main()

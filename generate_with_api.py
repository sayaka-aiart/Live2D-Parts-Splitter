"""
汎用・高稼働Live2Dパーツ分け 自動生成スクリプト (Google AI Studio / Gemini API 用)

どんなアニメ調立ち絵イラストにも対応する2段階パイプライン:
  Step 1 (--plan): 立ち絵を Gemini に解析させ、キャラ固有の前後関係・細分化・回り込み・乗算影を
                   含むパーツ分け計画 JSON (parts_plan.json) を自動生成
  Step 2 (--run):  parts_plan.json に基づき、クロマキー背景＆1:1高解像度クロップを自動作成して
                   Gemini Image API で全パーツ生成 → デスピル透過 → 元座標復元 → PSD出力

使い方:
  1. pip install google-genai pillow numpy opencv-python
  2. $env:GEMINI_API_KEY="YOUR_API_KEY"
  3. 計画生成 (Step 1):
       python generate_with_api.py --image path/to/character.png --plan
  4. パーツ一括生成 (Step 2):
       python generate_with_api.py --image path/to/character.png --run
"""

import argparse
import json
import os
import time
from io import BytesIO
import httpx
import numpy as np
from PIL import Image

from google import genai
from google.genai import errors, types

PLANNER_MODEL = os.environ.get("GEMINI_PLANNER_MODEL", "gemini-4-neon")
IMAGE_MODEL = os.environ.get("GEMINI_IMAGE_MODEL", "gemini-nano-banana-3")

PLANNER_PROMPT = """You are a senior Live2D Cubism rigger and art-separation director.
Analyze the attached character illustration and design a COMPLETE, high-articulation (高稼働) Live2D parts separation plan (50-75 layers) supporting large XYZ head/body rotation, full facial expressions, layered hair physics, articulated limbs, separate Multiply cast shadows, and 3D wrap-around parts not visible in the neutral front pose.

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
      "blend_mode": "normal|multiply|add",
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
"""

TEMPLATE_NORMAL = """Edit the reference character illustration for professional high-articulation Live2D rigging parts separation.
Target Part: {task}

STRICT RULES:
1. EXACT POSITION LOCK: Keep the EXACT same framing, canvas position, pixel alignment, scale, proportions, perspective, art style, lineart weight, brush texture, colors, and shading as the reference image. Do NOT recenter, zoom, crop, shift, tilt, or resize the target part.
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


def hex_to_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def chroma_key_to_rgba(rgb: np.ndarray, bg_hex: str) -> np.ndarray:
    f = rgb.astype(np.float32) / 255.0
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]

    if bg_hex.upper() == "#FF00FF":
        # Magenta chroma key (for green-heavy characters)
        excess = np.minimum(r, b) - g
        alpha = 1.0 - np.clip((excess - 0.08) / 0.30, 0.0, 1.0)
        alpha[alpha < 0.03] = 0.0
        alpha[alpha > 0.98] = 1.0
        r_out = np.minimum(r, g + 0.05)
        b_out = np.minimum(b, g + 0.05)
        g_out = g.copy()
    else:
        # Green chroma key (#00FF00)
        max_rb = np.maximum(r, b)
        excess = g - max_rb
        alpha = 1.0 - np.clip((excess - 0.08) / 0.30, 0.0, 1.0)
        alpha[alpha < 0.03] = 0.0
        alpha[alpha > 0.98] = 1.0
        g_out = np.minimum(g, max_rb + 0.02)
        r_out, b_out = r.copy(), b.copy()
        edge = (alpha > 0.03) & (alpha < 0.99)
        a_safe = np.maximum(alpha, 0.15)
        r_out[edge] = np.clip(r[edge] / a_safe[edge], 0.0, 1.0)
        b_out[edge] = np.clip(b[edge] / a_safe[edge], 0.0, 1.0)
        g_rec = (g[edge] - (1.0 - alpha[edge])) / a_safe[edge]
        g_out[edge] = np.clip(np.minimum(g_rec, np.maximum(r_out[edge], b_out[edge]) + 0.02), 0.0, 1.0)

    zero = alpha <= 0.0
    r_out[zero] = g_out[zero] = b_out[zero] = 0.0
    return np.stack([
        (r_out * 255).round().astype(np.uint8),
        (g_out * 255).round().astype(np.uint8),
        (b_out * 255).round().astype(np.uint8),
        (alpha * 255).round().astype(np.uint8),
    ], axis=-1)


def compute_crop_box(norm_box, w: int, h: int):
    xn, yn, sn = norm_box
    size = max(64, int(round(sn * min(w, h))))
    x0 = max(0, min(w - size, int(round(xn * w))))
    y0 = max(0, min(h - size, int(round(yn * h))))
    return (x0, y0, size)


class GenerationError(RuntimeError):
    pass


def check_generation_response(response):
    feedback = response.prompt_feedback
    block_reason = getattr(feedback, "block_reason", None)
    if block_reason and block_reason not in ("BLOCKED_REASON_UNSPECIFIED", "BLOCK_REASON_UNSPECIFIED"):
        raise GenerationError("Gemini blocked the request. Generation stopped.")
    if not response.candidates:
        raise GenerationError("Gemini did not return any candidates. Generation stopped.")
    candidate = response.candidates[0]
    reason = getattr(candidate.finish_reason, "value", candidate.finish_reason)
    if reason in {
        "SAFETY", "IMAGE_SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT",
        "IMAGE_PROHIBITED_CONTENT", "SPII", "RECITATION", "IMAGE_RECITATION", "MODEL_ARMOR",
    }:
        raise GenerationError(f"Gemini blocked the output ({reason}). Generation stopped.")
    return candidate


def run_plan(client, image_path: str, plan_path: str):
    img = Image.open(image_path).convert("RGBA")
    resp = client.models.generate_content(
        model=PLANNER_MODEL,
        contents=[PLANNER_PROMPT, img],
        config=types.GenerateContentConfig(
            temperature=0.2,
            response_mime_type="application/json",
        ),
    )
    check_generation_response(resp)
    plan = json.loads(resp.text)
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    print(f"[PLAN] Saved {len(plan.get('layers_front_to_back', []))} layers to {plan_path}")


def run_generate(client, image_path: str, plan_path: str, out_dir: str):
    with open(plan_path, "r", encoding="utf-8") as f:
        plan = json.load(f)

    bg_hex = plan.get("chroma_key_hex", "#00FF00")
    bg_rgb = hex_to_rgb(bg_hex)

    src = Image.open(image_path).convert("RGBA")
    w, h = src.size
    bg = Image.new("RGBA", (w, h), (*bg_rgb, 255))
    full_bg = Image.alpha_composite(bg, src).convert("RGB")

    # Prepare 1:1 crop images
    crops = {}
    for k, norm_box in plan.get("recommended_crops", {}).items():
        x0, y0, size = compute_crop_box(norm_box, w, h)
        crops[k] = (full_bg.crop((x0, y0, x0 + size, y0 + size)), (x0, y0, size))

    raw_dir = os.path.join(out_dir, "raw")
    parts_dir = os.path.join(out_dir, "parts")
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(parts_dir, exist_ok=True)

    full_aspect = "9:16" if h > w * 1.4 else ("16:9" if w > h * 1.4 else "1:1")

    for layer in plan["layers_front_to_back"]:
        lid = layer["id"]
        jp = layer["name_jp"]
        blend = layer.get("blend_mode", "normal")
        crop_key = layer.get("crop_source", "full_body")
        out_png = os.path.join(parts_dir, f"{lid}_{jp}.png")
        if os.path.exists(out_png):
            print(f"[SKIP] {out_png}")
            continue

        if crop_key in crops:
            ref_img, box = crops[crop_key]
            aspect = "1:1"
        else:
            ref_img, box = full_bg, None
            aspect = full_aspect

        if blend == "multiply":
            prompt = TEMPLATE_MULTIPLY.format(task=layer["part_task"])
        elif blend == "add":
            prompt = TEMPLATE_ADD.format(task=layer["part_task"])
        else:
            prompt = TEMPLATE_NORMAL.format(
                task=layer["part_task"],
                bg_hex=bg_hex,
                inpaint=layer.get("inpaint_instruction", ""),
            )

        print(f"[GEN] {lid} ({jp}) [{crop_key}/{blend}] ...")
        resp = client.models.generate_content(
            model=IMAGE_MODEL,
            contents=[prompt, ref_img],
            config=types.GenerateContentConfig(
                temperature=0.25,
                response_modalities=["IMAGE"],
                image_config=types.ImageConfig(aspect_ratio=aspect),
            ),
        )
        gen_rgb = None
        candidate = check_generation_response(resp)
        for p in (candidate.content.parts if candidate.content else None) or []:
            if p.inline_data is not None:
                gen_rgb = Image.open(BytesIO(p.inline_data.data)).convert("RGB")
                break
        if gen_rgb is None:
            print(f"[WARN] No image returned for {lid}")
            continue

        gen_rgb.save(os.path.join(raw_dir, f"{lid}.png"))

        if box is not None:
            x0, y0, size = box
            resized = gen_rgb.resize((size, size), Image.Resampling.LANCZOS)
            if blend == "multiply":
                canvas = Image.new("RGB", (w, h), (255, 255, 255))
                canvas.paste(resized, (x0, y0))
                canvas.save(out_png)
            elif blend == "add":
                canvas = Image.new("RGB", (w, h), (0, 0, 0))
                canvas.paste(resized, (x0, y0))
                canvas.save(out_png)
            else:
                rgba_crop = Image.fromarray(chroma_key_to_rgba(np.array(resized), bg_hex), "RGBA")
                canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                canvas.paste(rgba_crop, (x0, y0))
                canvas.save(out_png)
        else:
            resized = gen_rgb.resize((w, h), Image.Resampling.LANCZOS)
            if blend in ("multiply", "add"):
                resized.save(out_png)
            else:
                rgba = Image.fromarray(chroma_key_to_rgba(np.array(resized), bg_hex), "RGBA")
                rgba.save(out_png)

        print(f"[OK] Saved {out_png}")
        time.sleep(2.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True, help="Path to source character PNG (RGBA)")
    ap.add_argument("--out", default="output_api", help="Output directory")
    ap.add_argument("--plan", action="store_true", help="Step 1: Generate parts_plan.json")
    ap.add_argument("--run", action="store_true", help="Step 2: Generate all part PNGs from parts_plan.json")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    plan_path = os.path.join(args.out, "parts_plan.json")
    try:
        client = genai.Client()
    except ValueError:
        ap.exit(1, "Gemini API client initialization failed. Check the API key environment variable.\n")
    try:
        if args.plan:
            run_plan(client, args.image, plan_path)
        if args.run:
            run_generate(client, args.image, plan_path, args.out)
    except GenerationError as exc:
        ap.exit(1, f"{exc}\n")
    except errors.APIError as exc:
        ap.exit(1, f"Gemini API request failed (HTTP {exc.code}).\n")
    except httpx.RequestError:
        ap.exit(1, "Could not connect to the Gemini API.\n")


if __name__ == "__main__":
    main()

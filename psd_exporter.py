"""
PSD書き出し & クロマキー/乗算影/加算ハイライト変換ユーティリティ
Photoshop / CLIP STUDIO PAINT / Live2D Cubism 対応
"""

import struct
import numpy as np
import cv2
from PIL import Image

BLEND_MODE_KEYS = {
    "normal": b"norm",
    "multiply": b"mul ",
    "add": b"lddg",     # Linear Dodge (Add / 加算・発光)
    "screen": b"scrn",  # Screen (スクリーン)
}


def chroma_key_to_rgba(rgb: np.ndarray, bg_hex: str = "#00FF00") -> np.ndarray:
    """#00FF00 (Green) または #FF00FF (Magenta) クロマキー背景をデスピル付きでRGBA透過化"""
    f = rgb.astype(np.float32) / 255.0
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]

    if bg_hex.upper() == "#FF00FF":
        excess = np.minimum(r, b) - g
        alpha = 1.0 - np.clip((excess - 0.08) / 0.30, 0.0, 1.0)
        alpha[alpha < 0.03] = 0.0
        alpha[alpha > 0.98] = 1.0
        r_out = np.minimum(r, g + 0.04)
        b_out = np.minimum(b, g + 0.04)
        g_out = g.copy()
    else:
        max_rb = np.maximum(r, b)
        excess = g - max_rb
        alpha = 1.0 - np.clip((excess - 0.08) / 0.30, 0.0, 1.0)
        alpha[alpha < 0.03] = 0.0
        alpha[alpha > 0.98] = 1.0

        # Remove tiny isolated specks
        fg_bin = (alpha > 0.1).astype(np.uint8)
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(fg_bin, connectivity=8)
        for lbl in range(1, num_labels):
            if stats[lbl, cv2.CC_STAT_AREA] < 10:
                alpha[labels == lbl] = 0.0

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
        (r_out * 255.0).round().astype(np.uint8),
        (g_out * 255.0).round().astype(np.uint8),
        (b_out * 255.0).round().astype(np.uint8),
        (alpha * 255.0).round().astype(np.uint8),
    ], axis=-1)


def white_bg_shadow_to_rgba(rgb: np.ndarray) -> np.ndarray:
    """純白背景(#FFFFFF)上の乗算影画像を、白部分を透過したRGBAへ変換（影の色はそのまま保持）"""
    darkness = 255.0 - np.min(rgb.astype(np.float32), axis=-1)
    # darkness <= 2 -> transparent, >= 8 -> opaque (preserves full Multiply color)
    alpha = np.clip((darkness - 2.0) / 6.0, 0.0, 1.0)
    rgba = np.zeros((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
    rgba[:, :, :3] = rgb
    rgba[:, :, 3] = (alpha * 255.0).round().astype(np.uint8)
    return rgba


def black_bg_highlight_to_rgba(rgb: np.ndarray) -> np.ndarray:
    """純黒背景(#000000)上の加算ハイライト画像を、黒部分を透過したRGBAへ変換"""
    bright = np.max(rgb.astype(np.float32), axis=-1)
    alpha = np.clip((bright - 4.0) / 10.0, 0.0, 1.0)
    rgba = np.zeros((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
    rgba[:, :, :3] = rgb
    rgba[:, :, 3] = (alpha * 255.0).round().astype(np.uint8)
    return rgba


def composite_layers_rgba(layers_bottom_to_top, width: int, height: int) -> Image.Image:
    """
    normal / multiply / add / screen ブレンドモードを考慮してプレビュー画像を合成する。
    Each layer may supply bounds (left, top, right, bottom) when rgba is already cropped.
    """
    dst_rgb = np.zeros((height, width, 3), dtype=np.float32)
    dst_a = np.zeros((height, width, 1), dtype=np.float32)

    for item in layers_bottom_to_top:
        if not item.get("visible", True):
            continue
        rgba = item["rgba"]
        if rgba is None:
            continue
        blend = item.get("blend_mode", "normal")
        op = float(item.get("opacity", 255)) / 255.0

        bounds = item.get("bounds")
        if bounds is None:
            ys, xs = np.where(rgba[:, :, 3] > 0)
            if not len(xs):
                continue
            y0, y1 = int(ys.min()), int(ys.max()) + 1
            x0, x1 = int(xs.min()), int(xs.max()) + 1
            sub_rgba = rgba[y0:y1, x0:x1]
        else:
            x0, y0, x1, y1 = bounds
            sub_rgba = rgba
        sub_dst_rgb = dst_rgb[y0:y1, x0:x1]
        sub_dst_a = dst_a[y0:y1, x0:x1]

        src_rgb = sub_rgba[:, :, :3].astype(np.float32) / 255.0
        src_a = (sub_rgba[:, :, 3:4].astype(np.float32) / 255.0) * op

        if blend == "multiply":
            blended = sub_dst_rgb * src_rgb
        elif blend == "add":
            blended = np.clip(sub_dst_rgb + src_rgb, 0.0, 1.0)
        elif blend == "screen":
            blended = 1.0 - (1.0 - sub_dst_rgb) * (1.0 - src_rgb)
        else:
            blended = src_rgb

        out_a = src_a + sub_dst_a * (1.0 - src_a)
        safe_a = np.maximum(out_a, 1e-6)
        eff_src = sub_dst_a * blended + (1.0 - sub_dst_a) * src_rgb
        out_rgb = (src_a * eff_src + sub_dst_a * (1.0 - src_a) * sub_dst_rgb) / safe_a

        dst_rgb[y0:y1, x0:x1] = np.where(out_a > 1e-5, out_rgb, 0.0)
        dst_a[y0:y1, x0:x1] = out_a

    out = np.concatenate([
        np.clip(dst_rgb * 255.0, 0, 255).round().astype(np.uint8),
        np.clip(dst_a * 255.0, 0, 255).round().astype(np.uint8),
    ], axis=-1)
    return Image.fromarray(out, "RGBA")


def write_psd(layers_bottom_to_top, width: int, height: int, output_path: str) -> Image.Image:
    """
    Adobe Photoshop PSD (Version 1, 8-bit RGBA) を書き出す。
    layers_bottom_to_top: list of dicts:
      {
        "name": str (日本語可),
        "rgba": np.ndarray (H, W, 4) uint8,
        "blend_mode": "normal"|"multiply"|"add"|"screen",
        "opacity": int (0..255, default 255),
        "visible": bool (default True)
      }
    """
    def pack_pascal_string(s: bytes, pad_to: int = 4) -> bytes:
        s = s[:255]
        raw = struct.pack(">B", len(s)) + s
        rem = len(raw) % pad_to
        if rem != 0:
            raw += b"\x00" * (pad_to - rem)
        return raw

    def pack_unicode_name_block(name: str) -> bytes:
        utf16 = name.encode("utf-16-be")
        data = struct.pack(">I", len(name)) + utf16
        if len(data) % 4 != 0:
            data += b"\x00" * (4 - (len(data) % 4))
        return b"8BIMluni" + struct.pack(">I", len(data)) + data

    layer_records = bytearray()
    channel_image_data = bytearray()

    valid_layers = [l for l in layers_bottom_to_top if l.get("rgba") is not None]

    for item in valid_layers:
        name = item["name"]
        rgba = item["rgba"]
        blend_key = BLEND_MODE_KEYS.get(item.get("blend_mode", "normal"), b"norm")
        opacity = int(np.clip(item.get("opacity", 255), 0, 255))
        visible = item.get("visible", True)
        flags = 0 if visible else 2  # bit 1 (0x02) = hidden

        alpha = rgba[:, :, 3]
        ys, xs = np.where(alpha > 0)
        if len(xs) == 0:
            top, left, bottom, right = 0, 0, 0, 0
            crop = np.zeros((0, 0, 4), dtype=np.uint8)
        else:
            top, bottom = int(ys.min()), int(ys.max()) + 1
            left, right = int(xs.min()), int(xs.max()) + 1
            crop = rgba[top:bottom, left:right]

        ch_order = [(-1, 3), (0, 0), (1, 1), (2, 2)]
        ch_bytes_list = []
        for ch_id, idx in ch_order:
            if crop.size == 0:
                ch_data = struct.pack(">H", 0)
            else:
                ch_data = struct.pack(">H", 0) + crop[:, :, idx].tobytes()
            ch_bytes_list.append((ch_id, ch_data))

        layer_records += struct.pack(">iiii", top, left, bottom, right)
        layer_records += struct.pack(">H", len(ch_bytes_list))
        for ch_id, ch_data in ch_bytes_list:
            layer_records += struct.pack(">hI", ch_id, len(ch_data))
            channel_image_data += ch_data

        layer_records += b"8BIM" + blend_key
        layer_records += struct.pack(">BBBB", opacity, 0, flags, 0)

        ascii_name = name.encode("ascii", errors="replace")
        extra = bytearray()
        extra += struct.pack(">I", 0)
        extra += struct.pack(">I", 0)
        extra += pack_pascal_string(ascii_name, pad_to=4)
        extra += pack_unicode_name_block(name)

        layer_records += struct.pack(">I", len(extra))
        layer_records += extra

    layer_info = bytearray()
    layer_info += struct.pack(">h", len(valid_layers))
    layer_info += layer_records
    layer_info += channel_image_data
    if len(layer_info) % 2 == 1:
        layer_info += b"\x00"

    lm_section = bytearray()
    lm_section += struct.pack(">I", len(layer_info))
    lm_section += layer_info
    lm_section += struct.pack(">I", 0)

    comp_img = composite_layers_rgba(valid_layers, width, height)
    comp_arr = np.array(comp_img)

    with open(output_path, "wb") as f:
        f.write(b"8BPS")
        f.write(struct.pack(">H", 1))
        f.write(b"\x00" * 6)
        f.write(struct.pack(">H", 4))
        f.write(struct.pack(">II", height, width))
        f.write(struct.pack(">H", 8))
        f.write(struct.pack(">H", 3))

        f.write(struct.pack(">I", 0))
        f.write(struct.pack(">I", 0))

        f.write(struct.pack(">I", len(lm_section)))
        f.write(lm_section)

        f.write(struct.pack(">H", 0))
        for idx in (0, 1, 2, 3):
            f.write(comp_arr[:, :, idx].tobytes())

    return comp_img

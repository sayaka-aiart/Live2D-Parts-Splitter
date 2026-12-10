"""
PSD書き出し & クロマキー/乗算影/加算ハイライト変換ユーティリティ
Photoshop / CLIP STUDIO PAINT / Live2D Cubism 対応
"""

import shutil
import struct
import tempfile
from io import BytesIO
import numpy as np
import cv2
from PIL import Image, features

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

        bounds, sub_rgba = layer_crop(item)
        if bounds is None:
            continue
        x0, y0, x1, y1 = bounds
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


def layer_crop(item):
    rgba = item["rgba"]
    bounds = item.get("bounds")
    if bounds is not None:
        return bounds, rgba
    alpha = rgba[:, :, 3]
    rows = np.flatnonzero(alpha.any(axis=1))
    if not len(rows):
        return None, rgba[:0, :0]
    cols = np.flatnonzero(alpha.any(axis=0))
    x0, y0, x1, y1 = int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1
    return (x0, y0, x1, y1), rgba[y0:y1, x0:x1]


class PsdSizeError(ValueError):
    pass


def encode_layer_channel(channel):
    if channel.size and features.check_codec("libtiff"):
        # TIFF PackBits uses the same packets as PSD RLE. One row per strip
        # lets libtiff encode the scanlines and supply their byte counts.
        with BytesIO() as tiff:
            Image.fromarray(channel).save(tiff, format="TIFF", compression="packbits", tiffinfo={278: 1})
            with Image.open(tiff) as encoded:
                offsets = encoded.tag_v2[273]
                counts = encoded.tag_v2[279]
                rows_per_strip = encoded.tag_v2[278]
            if (rows_per_strip == 1 and len(counts) == channel.shape[0]
                    and max(counts) <= 0xFFFF and sum(counts) + 2 * len(counts) < channel.nbytes):
                with tiff.getbuffer() as data:
                    rows = b"".join(data[start:start+length] for start, length in zip(offsets, counts))
                return 1, struct.pack(f">{len(counts)}H", *counts) + rows
    return 0, channel.tobytes()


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
    layer_count = 0
    channels = ((-1, 3), (0, 0), (1, 1), (2, 2))

    def record_layers(channel_file):
        nonlocal layer_count
        for item in layers_bottom_to_top:
            if item.get("rgba") is None:
                continue
            layer_count += 1
            name = item["name"]
            bounds, crop = layer_crop(item)
            left, top, right, bottom = bounds or (0, 0, 0, 0)
            layer_records.extend(struct.pack(">iiiiH", top, left, bottom, right, len(channels)))
            for channel_id, idx in channels:
                method, data = encode_layer_channel(crop[:, :, idx])
                layer_records.extend(struct.pack(">hI", channel_id, len(data) + 2))
                channel_file.write(struct.pack(">H", method))
                channel_file.write(data)

            flags = 0 if item.get("visible", True) else 2
            opacity = int(np.clip(item.get("opacity", 255), 0, 255))
            blend_key = BLEND_MODE_KEYS.get(item.get("blend_mode", "normal"), b"norm")
            layer_records.extend(b"8BIM" + blend_key)
            layer_records.extend(struct.pack(">BBBB", opacity, 0, flags, 0))
            extra = (b"\x00" * 8 + pack_pascal_string(name.encode("ascii", errors="replace"))
                     + pack_unicode_name_block(name))
            layer_records.extend(struct.pack(">I", len(extra)))
            layer_records.extend(extra)
            yield {**item, "rgba": crop, "bounds": bounds}

    with tempfile.TemporaryFile() as channel_file:
        comp_img = composite_layers_rgba(record_layers(channel_file), width, height)
        layer_info_size = 2 + len(layer_records) + channel_file.tell()
        padding = layer_info_size % 2
        layer_info_size += padding
        section_size = layer_info_size + 8
        # A standard ResolutionInfo resource keeps the image resources section
        # readable by Cubism, which rejects it when empty.
        resolution_info = struct.pack(">IHHIHH", 72 << 16, 1, 1, 72 << 16, 1, 1)
        resources = struct.pack(">4sH2xI", b"8BIM", 1005, len(resolution_info)) + resolution_info
        if section_size + len(resources) + 40 + width * height * 4 > 2_000_000_000:
            raise PsdSizeError("圧縮後もPSDが2GBを超えます。出力解像度を下げてください")

        channel_file.seek(0)
        with open(output_path, "wb") as f:
            f.write(struct.pack(">4sH6xHIIHH", b"8BPS", 1, 4, height, width, 8, 3))
            f.write(struct.pack(">II", 0, len(resources)))
            f.write(resources)
            f.write(struct.pack(">IIh", section_size, layer_info_size, layer_count))
            f.write(layer_records)
            shutil.copyfileobj(channel_file, f, length=1024 * 1024)
            f.write(b"\x00" * padding)
            # Global mask length and an uncompressed merged image.
            f.write(struct.pack(">IH", 0, 0))
            for channel in "RGBA":
                f.write(comp_img.getchannel(channel).tobytes())

    return comp_img

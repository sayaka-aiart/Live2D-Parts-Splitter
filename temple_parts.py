"""Build an ear-side backing lock from hair already registered on the canvas."""
import numpy as np
from PIL import Image


def face_bounds(image):
    # Ignore faint chroma-key residue and sparse specks outside the face.
    mask = np.asarray(image.getchannel("A")) >= 128
    def limits(counts):
        idx = np.flatnonzero(counts >= max(4, counts.max() * .05))
        if len(idx) < 16:
            raise ValueError("顔ベースの不透明な領域が不足しています")
        return int(idx[0]), int(idx[-1] + 1)
    left, right = limits(mask.sum(axis=0))
    top, bottom = limits(mask.sum(axis=1))
    return left, top, right, bottom


def backing_lock(image, bounds, side, width_percent):
    """Sample a continuous strip, preserving left/right-specific painted strands."""
    left, top, right, bottom = bounds
    w, h = right - left, bottom - top
    cx = (left + right) / 2
    sign = -1 if side == "left" else 1
    # Scan outward from the centre. Limit the source to the temple, excluding tails.
    x = np.arange(round(cx), round(cx + sign * w * .82), sign)
    x = x[(x >= 0) & (x < image.width)]
    y = np.arange(round(top + .22*h), round(top + .51*h))
    pixels = np.asarray(image)[y[:, None], x]
    tracks = []
    for j, row in enumerate(pixels[:, :, 3]):
        runs = np.flatnonzero(np.diff(np.r_[False, row >= 100, False])).reshape(-1, 2)
        candidates = [(a,b) for a,b in runs if b-a >= max(3, w*.025) and b > w*.26]
        if candidates:
            a,b = max(candidates, key=lambda pair: pair[1]-pair[0])
            tracks.append((j,a,b))
    if len(tracks) < len(y)*.55:
        raise ValueError(("画面左" if sign < 0 else "画面右") + "の横髪が不足しています。顔と同じ位置にある横髪を選んでください")
    # Trace the strand through the usable rows, tapering into two uneven tips.
    out = Image.new("RGBA", image.size)
    height = max(16, round(.49*h))
    width = max(6, round(w*width_percent/100))
    # Smooth quantized boundaries before sampling, to avoid jagged ink lines.
    tracks = np.asarray(tracks, dtype=float)
    radius = min(len(tracks)//4, max(2, round(.018*h)))
    kernel = np.hanning(2*radius+1)
    for k in (1,2):
        values = np.pad(tracks[:,k], radius, mode="edge")
        tracks[:,k] = np.convolve(values, kernel/kernel.sum(), mode="valid")
    # Keep the source away from the dark outer contour. It would otherwise
    # appear as a duplicate outline under the original lock.
    margin = round(.10*w)
    patch = np.zeros((height,width+2*margin,4), dtype=np.uint8)
    for j,t in enumerate(np.linspace(0,1,height)):
        v,a,b = (np.interp(t*(len(tracks)-1), np.arange(len(tracks)), col)
                 for col in tracks.T)
        bend = w*(.057*np.sin(np.pi*t) - .035*t)
        u = (np.arange(patch.shape[1])+.5-margin-bend)/width
        coord = np.clip(a + (.055+.89*u)*(b-a-1),0,len(x)-1)
        i = coord.astype(int)
        f = (coord-i)[:,None]
        def sample(row):
            return pixels[row,i]*(1-f) + pixels[row,np.minimum(i+1,len(x)-1)]*f
        patch[j] = sample(int(v))*(1-v%1) + sample(int(np.ceil(v)))*(v%1)
        root = .025+.52*(u-.55)**2
        tip = .96-.88*np.abs(u-.27)**1.45-.11*np.exp(-((u-.49)/.055)**2)
        edge = np.minimum.reduce([t-root,tip-t,u*.42,(1-u)*.42])
        patch[j,:,3] = patch[j,:,3]*np.clip(edge*height/4,0,1)
    patch[patch[:,:,3]==0] = 0
    offset = round(cx+sign*w*.46-patch.shape[1]/2)
    out.paste(Image.fromarray(patch if sign>0 else patch[:,::-1]), (offset,round(top+.245*h)))
    if not out.getbbox():
        raise ValueError("回り込み素材を配置できません。顔の位置を確認してください")
    return out


PROFILE_PROMPT = """Create one 3:2 reference sheet of this exact character's head, two equally sized
full side profiles on white. Left half: viewer-left hair from the input, character's right ear
visible, nose points RIGHT. Right half: viewer-right hair, character's left ear visible, nose
points LEFT. Both noses point inward. Match scale, level eye line, zero pitch, no overlap.
Preserve the original asymmetric accessories and hair parting on their respective sides.
Show the complete temple hair flowing back from the outer eye hairline over and behind
each ear. Keep the ear, skin, fringe, side lock and rear hair boundaries distinct. No text."""


def place_profile_lock(encoded, canvas_size, bounds, side, width_percent):
    """Place a user-traced, transparent profile lock in front-view canvas coordinates."""
    import base64
    from io import BytesIO

    if not isinstance(encoded, str) or not encoded or len(encoded) > 24_000_000:
        raise ValueError("左右の切り出し画像を確認してください")
    try:
        with Image.open(BytesIO(base64.b64decode(encoded, validate=True)), formats=["PNG"]) as src:
            if max(src.size) > 4096 or src.mode != "RGBA":
                raise ValueError
            lock = src.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("切り出しは4096px以内の透過PNGを使用してください") from exc
    box = lock.getchannel("A").getbbox()
    if not box or min(box[2]-box[0], box[3]-box[1]) < 4:
        raise ValueError("毛束の輪郭を広く囲んでください")
    lock = lock.crop(box)
    left, top, right, bottom = bounds
    w = max(1, round((right-left)*width_percent/100))
    scale = min(w/lock.width, .57*(bottom-top)/lock.height)
    lock = lock.resize(tuple(max(1, round(n*scale)) for n in lock.size), Image.Resampling.LANCZOS)
    x = left - .18*lock.width if side == "left" else right - .82*lock.width
    y = top + .46*(bottom-top)
    result = Image.new("RGBA", canvas_size)
    result.alpha_composite(lock, (round(x), round(y)))
    return result

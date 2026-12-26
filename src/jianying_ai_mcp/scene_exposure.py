"""Re-expose one completed double print, without sampling the presenter or the next shot."""
from __future__ import annotations

from math import cos, isfinite, radians, sin
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .scene_continuity import RECTS
from .scene_frames import proxy_frames


_LIVE = "补充镜头"
_PRINT = "分镜留样"
_DESKS = ("分镜桌面", "分镜对照底层 1")
_SIZE = (1080, 1920)


def _layers(tracks, cut_frame):
    """Only consider lanes emitted for a division. Never open a camera or audio file."""
    at = (cut_frame-1)*1_000_000//30
    stop = cut_frame*1_000_000//30
    found = {}
    for track in tracks:
        name = track["name"]
        if track.get("type") != "video" or not (
                name in (_LIVE, _PRINT, "分镜桌面", "分镜任务纸")
                or name.startswith(("分镜对照底层 ", "分镜对照上层 "))):
            continue
        for clip in track["segments"]:
            end = clip["start"]+clip["duration"]
            if not clip["start"] <= at < end:
                continue
            if name in found or clip["volume"] != 0 or abs(end-stop) > 1:
                raise ValueError("双幅页未在同一帧结束")
            found[name] = clip
    names = list(found)
    if (not names or names[0] not in _DESKS or names.index(_LIVE) >= names.index(_PRINT)
            or tuple(found[_LIVE]["panel_rect"]) != RECTS["delivery"]
            or found[_PRINT]["start"] != found[_LIVE]["start"]):
        raise ValueError("缺少完整双幅页")
    return found


def _source_time(clip, frame):
    # _align_targets floors shared target edges. _pose keys stay on the
    # unmodified source clock, so use the integer program-frame offset.
    count = round(clip["duration"]*30/1e6)
    local = frame-round(clip["start"]*30/1e6)
    if not 0 <= local < count or clip["source_start"] < 0 or clip["source_duration"] <= 0:
        raise ValueError("分镜帧超出源区间")
    return clip["source_start"]+round(clip["source_duration"]*local/count)


def _picture(clip, time, *, live):
    path = Path(clip["source"])
    if not path.is_file():
        raise ValueError("缺少双幅素材")
    size = tuple(clip["panel_rect"][2:])
    if path.suffix.lower() == ".png":
        with Image.open(path) as image:
            if image.size != size:
                raise ValueError("分镜底片尺寸不符")
            return image.convert("RGBA")
    if not live or path.suffix.lower() != ".mp4":
        raise ValueError("双幅镜头需要本地静音代理")
    # These are the reviewed 30 fps panel proxies, never the original media.
    # Select the latest PTS <= time, including when the 30 fps timestamp
    # itself was floored by a microsecond. Never round up to the next shot.
    index = ((time+1)*30-1)//1_000_000
    if index*1_000_000//30 >= clip["source_start"]+clip["source_duration"]:
        raise ValueError("双幅镜头没有可用的最后一帧")
    with proxy_frames(clip, index) as read:
        return Image.fromarray(cv2.cvtColor(read(), cv2.COLOR_BGR2RGBA))


def _expose(canvas, clip, time, image, required_center=None):
    base = clip["clip"]
    values = dict(position_x=base.get("transform_x", 0), position_y=base.get("transform_y", 0),
                  uniform_scale=base["scale_x"], alpha=base.get("alpha", 1.), rotation=base.get("rotation", 0))
    curves = {}
    for key in clip.get("keyframes", ()):
        curve = curves.setdefault(key["property"], [])
        if key["property"] not in values or curve and curve[-1][0] >= key["time"]:
            raise ValueError("分镜关键帧无法插值")
        curve.append((key["time"], key["value"]))
    for prop, keys in curves.items():
        values[prop] = float(np.interp(time, *zip(*keys)))
    if not all(isfinite(v) for v in values.values()) or not 0 <= values["alpha"] <= 1:
        raise ValueError("分镜变换参数无效")
    w, h = image.size
    scale = values["uniform_scale"]/max(w/1080, h/1920)
    if scale <= 0 or base["scale_x"] != base["scale_y"]:
        raise ValueError("双幅页仅允许等比缩放")
    x, y = (1+values["position_x"])*540, (1-values["position_y"])*960
    left, top = x-w/2, y-h/2
    alpha = values["alpha"]
    if alpha < 1:
        image.putalpha(image.getchannel("A").point(lambda a: round(a*alpha)))
    # Inverse canvas-to-source transform about pixel centres. The editor's
    # positive angles are clockwise and positive native Y points upwards.
    angle = radians(values["rotation"])
    c, s = cos(angle)/scale, sin(angle)/scale
    if required_center is not None:
        u, v = required_center
        ix, iy = w/2+c*(u-x)+s*(v-y), h/2-s*(u-x)+c*(v-y)
        if not (0 <= ix < w and 0 <= iy < h and image.getpixel((int(ix), int(iy)))[3]):
            raise ValueError("双幅印样不在核对过的停留位置")
    # Preserve 1:1 registered prints, including the 6-place key rounding in _pose.
    if (values["rotation"] == 0 and abs(scale-1)*max(w, h) < .001 and
            abs(left-round(left)) < .001 and abs(top-round(top)) < .001):
        canvas.alpha_composite(image, (round(left), round(top)))
        return
    inverse = (c, s, w/2-c*x-s*y, -s, c, h/2+s*x-c*y)
    canvas.alpha_composite(image.transform(_SIZE, Image.Transform.AFFINE, inverse, Image.Resampling.BILINEAR))


def last_division(tracks, cut_frame: int) -> np.ndarray | None:
    """Return a contiguous 1080 × 1920 uint8 BGR still at cut_frame - 1.

    Call after speaker_edit.direct with the exclusive end of the delivery.
    If any required plate cannot be reconstructed, retain the ordinary cut.
    """
    if type(cut_frame) is not int or cut_frame <= 0:
        return None
    try:
        active = _layers(tracks, cut_frame)
        canvas = Image.new("RGBA", _SIZE)
        for name, clip in active.items():
            time = _source_time(clip, cut_frame-1)
            image = _picture(clip, time, live=name == _LIVE)
            center = {_LIVE: (540, 1137), _PRINT: (540, 529)}.get(name)
            _expose(canvas, clip, time, image, center)
            if name in _DESKS and canvas.getchannel("A").getextrema() != (255, 255):
                return None
        frame = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGBA2BGR)
        return frame if frame.any() else None
    except Exception:
        # A return is optional. A decoder or incomplete graphic must not
        # interrupt compilation or put a partial plate over the speaker.
        return None

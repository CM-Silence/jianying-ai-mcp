"""Stream a short silent motion layer, leaving the shot and the voice on their native tracks."""
from __future__ import annotations

from contextlib import contextmanager
import subprocess
from tempfile import TemporaryFile

import cv2

from .portrait_focus import _pipe
from .production_graphics import ProductionError
from .production_layouts import ALPHA_MOV


@contextmanager
def proxy_frames(clip, first=0):
    """Read a rendered, square-pixel local panel. No arbitrary URL or original media decoding."""
    cap = cv2.VideoCapture(str(clip["source"]))
    try:
        if not cap.isOpened() or (first and not cap.set(cv2.CAP_PROP_POS_FRAMES, first)):
            raise ProductionError("找不到分镜动作所需的源画面")
        size = tuple(clip["panel_rect"][2:])

        def read():
            ok, source = cap.read()
            if not ok or source.shape[1::-1] != size:
                raise ProductionError("分镜动作需要同尺寸的连续源帧")
            return source

        yield read
    finally:
        cap.release()


def encode_layer(settings, path, size, frames, *, alpha=False):
    w, h = size
    encoding = ALPHA_MOV if alpha else ("-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p")
    cmd = [str(settings.ffmpeg_exe), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pixel_format", "bgra" if alpha else "bgr24", "-video_size", f"{w}x{h}",
           "-framerate", "30", "-i", "pipe:0", "-an", *encoding, str(path)]
    try:
        with TemporaryFile(dir=path.parent) as log, _pipe(cmd, log, stdin=subprocess.PIPE) as encoder:
            for frame in frames:
                if frame.shape != (h, w, 4 if alpha else 3) or frame.dtype != "uint8":
                    raise ProductionError("分镜动作画幅与轨道不匹配")
                encoder.stdin.write(frame.tobytes())
            encoder.stdin.close()
            if encoder.wait():
                log.seek(0)
                raise ProductionError("分镜动作编码失败 " + log.read().decode(errors="replace")[-500:])
    except BrokenPipeError as exc:
        raise ProductionError("分镜动作编码中断") from exc

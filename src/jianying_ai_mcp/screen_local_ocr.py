"""Optional, offline fallback for explicitly requested screen text only.

Load fixed weights, never the wheel's Python. Nothing downloads during inspection.
Detection and recognition operate solely inside the approved crop, in memory.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
from io import BytesIO
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

import cv2
import numpy as np

from .openfilm_runtime import runtime_home

_URL = ("https://files.pythonhosted.org/packages/ba/12/1e5497183bdbe782dbb91bad1d0d2297dba4d2831b2652657f7517bfc6df/"
        "rapidocr_onnxruntime-1.4.4-py3-none-any.whl")
_WHEEL = (14915192, "971d7d5f223a7a808662229df1ef69893809d8457d834e6373d3854bc1782cbf")
_WEIGHTS = {
    "ch_PP-OCRv4_det_infer.onnx": (4745517, "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9"),
    "ch_PP-OCRv4_rec_infer.onnx": (10857958, "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b"),
}


def model_dir():
    return runtime_home()/"models"/"screen-ocr-v4"


def _verify(data, expected):
    return len(data) == expected[0] and hashlib.sha256(data).hexdigest() == expected[1]


def available():
    try:
        return all((model_dir()/name).stat().st_size == meta[0] and _verify((model_dir()/name).read_bytes(), meta)
                   for name, meta in _WEIGHTS.items())
    except OSError:
        return False


def install_models():
    target = model_dir()
    if available():
        return target
    if target.exists():
        raise ValueError("已有录屏 OCR 模型缺失或校验不符，请先核对模型目录")
    with urlopen(_URL, timeout=120) as response:
        raw = response.read(_WHEEL[0]+1)
    if not _verify(raw, _WHEEL):
        raise ValueError("录屏 OCR 下载校验失败")
    target.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(BytesIO(raw)) as archive, TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)/"models"
        stage.mkdir()
        for name, meta in _WEIGHTS.items():
            data = archive.read("rapidocr_onnxruntime/models/"+name)
            if not _verify(data, meta):
                raise ValueError("录屏 OCR 模型校验失败")
            (stage/name).write_bytes(data)
        stage.rename(target)
    return target


@lru_cache(maxsize=1)
def _models(folder):
    if not available():
        return None
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    det, rec = (ort.InferenceSession(str(folder/name), sess_options=opts, providers=["CPUExecutionProvider"])
                for name in _WEIGHTS)
    alphabet = [""]+rec.get_modelmeta().custom_metadata_map["character"].splitlines()+[" "]
    return det, rec, alphabet


def _infer(net, image):
    pixels = image.transpose(2, 0, 1)[None].astype(np.float32)/127.5-1.
    return net.run(None, {net.get_inputs()[0].name: pixels})[0][0]


def _decode(output, alphabet):
    ids = output.argmax(axis=-1)
    keep = (ids != 0) & (ids != np.r_[-1, ids[:-1]])
    if not keep.any() or np.mean(output.max(axis=-1)[keep]) < .9:
        return ""
    return "".join(alphabet[k] for k in ids[keep])


def _labels(image, models, scale):
    det, rec, alphabet = models
    h, w = image.shape[:2]
    scale = min(1536/max(w, h), scale)
    size = tuple(max(32, round(side*scale/32)*32) for side in (w, h))
    enlarged = cv2.resize(image, size, interpolation=cv2.INTER_CUBIC)
    heat = _infer(det, enlarged)[0]
    regions, _ = cv2.findContours((heat > .28).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for region in sorted(regions, key=cv2.contourArea, reverse=True)[:48]:
        x, y, u, v = cv2.boundingRect(region)
        if min(u, v) < 4 or u < .8*v or heat[y:y+v, x:x+u].max() < .56:
            continue
        pad = round(.8*u*v/(u+v))
        part = enlarged[max(0, y-pad):y+v+pad, max(0, x-pad):x+u+pad]
        width = max(12, min(1152, round(48*part.shape[1]/part.shape[0])))
        yield _decode(_infer(rec, cv2.resize(part, (width, 48))), alphabet)


def confirms(image, token):
    """Return a match only. Never store or report unrelated OCR output."""
    try:
        models = _models(model_dir())
        query = "".join(token.casefold().split())
        if not models or not query:
            return False
        # UI antialiasing first. A second scale suppresses single-pixel steps in bitmap fonts.
        for frame, scale in ((image, 1.7), (cv2.medianBlur(image, 3), 2.5)):
            if any(query in "".join(line.casefold().split()) for line in _labels(frame, models, scale)):
                return True
    except (OSError, ImportError, RuntimeError, ValueError, KeyError, IndexError, cv2.error):
        logging.getLogger(__name__).warning("本机录屏 OCR 未能确认指定词，请看原图")
    return False

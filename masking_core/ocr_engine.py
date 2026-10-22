"""
Local OCR engine (RapidOCR + ONNX Runtime).
============================================
One engine per process, loaded on first use. Works on AVX-only CPUs (no AVX2,
no GPU needed). Nothing is sent anywhere: OCR runs on this server.

Models: RapidOCR keeps its PP-OCRv5 ONNX models inside its package folder and
downloads them on first use. Set MG_OCR_MODEL_DIR to use a pre-downloaded copy
instead (the Docker image downloads them at build time, so the hospital server
needs no internet).

Usage:
    blocks = get_engine().extract_blocks(pil_image)   # [{text, confidence, bbox}]
"""

import logging
import multiprocessing
import os
import threading
import time

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)


class OnnxOCREngine:
    """RapidOCR wrapper returning [{text, confidence, bbox}, ...]."""

    def __init__(self):
        self.ocr = None

    def initialize(self):
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        # Real CPU count (avoids pthread_setaffinity_np errors in LXC/containers).
        num_threads = multiprocessing.cpu_count()
        params = {
            # Mobile detection + recognition: server models are 5-30x slower
            # for no meaningful accuracy gain on printed patient labels.
            "Det.ocr_version": OCRVersion.PPOCRV5,
            "Det.model_type": ModelType.MOBILE,
            "Det.limit_type": "min",
            "Det.limit_side_len": 736,
            "Det.box_thresh": 0.3,        # catches faint/small text
            "Det.unclip_ratio": 2.0,      # slightly larger boxes = more text margin
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
            "Rec.lang_type": LangRec.CH,  # "ch" vocabulary covers English fully
            "Global.use_cls": False,      # rotation is handled by rotation.py
            "Global.log_level": "warning",
            "EngineConfig.onnxruntime.intra_op_num_threads": num_threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": num_threads,
        }
        model_dir = os.environ.get("MG_OCR_MODEL_DIR")
        if model_dir:
            params["Global.model_root_dir"] = model_dir
        self.ocr = RapidOCR(params=params)

    def extract_blocks(self, image: Image.Image) -> list[dict]:
        """Run OCR on a PIL image, return [{text, confidence, bbox}, ...]."""
        result = self.ocr(np.array(image.convert("RGB")))
        if result is None or result.boxes is None:
            return []
        blocks = []
        for box, text, score in zip(result.boxes, result.txts, result.scores):
            xs = [pt[0] for pt in box]
            ys = [pt[1] for pt in box]
            bbox = (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))
            blocks.append({"text": text, "confidence": float(score), "bbox": bbox})
        return blocks


_engine: OnnxOCREngine | None = None
_lock = threading.Lock()


def get_engine() -> OnnxOCREngine:
    """The process-wide engine, loaded on first use (~seconds)."""
    global _engine
    if _engine is None:
        with _lock:
            if _engine is None:
                logger.info("masking_core: loading OCR engine (RapidOCR + PP-OCRv5)...")
                t0 = time.perf_counter()
                engine = OnnxOCREngine()
                engine.initialize()
                _engine = engine
                logger.info("masking_core: OCR engine ready in %.1fs", time.perf_counter() - t0)
    return _engine

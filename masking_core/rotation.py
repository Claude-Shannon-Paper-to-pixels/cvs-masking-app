"""
Page-rotation detection and correction for scanned / photographed PDFs.
========================================================================
Several KCM document types are scanned or photographed sideways (e.g. the
Ryles tube package). If the page is rotated, local classification and PII
extraction both fail — which means PII would NOT be masked and the document
would reach the cloud unredacted. Correcting rotation up front is therefore
a privacy requirement, not just an accuracy nicety.

Strategy: OCR page 1 at all four 90-degree orientations and keep the one that
yields the most readable text. If the page is rotated, rebuild the whole PDF
upright (rasterized) so every downstream stage works in one consistent space.
"""

import io
import logging
import os
import statistics
import tempfile

import pypdfium2 as pdfium

try:
    import pymupdf as fitz
except ImportError:  # older installs only expose `fitz`
    import fitz

from masking_core.ocr_engine import get_engine

logger = logging.getLogger(__name__)

DETECT_DPI = 140   # low DPI is enough to score orientations
RENDER_DPI = 200   # DPI of the rebuilt upright PDF (matches the rest of the pipeline)


def _block_metrics(image) -> tuple[float, float]:
    """OCR an image and return (median_box_aspect_ratio, text_score).

    - aspect ratio  = box width / height. Real text lines are wide-and-short
      when upright (>1) and tall-and-narrow when the page is rotated 90/270.
      RapidOCR de-rotates each text line internally, so it *reads* rotated
      pages too — meaning text_score alone cannot tell orientation, but the
      geometry of the boxes still can.
    - text_score    = recognized characters weighted by confidence; used only
      to choose direction once the axis is known.
    """
    blocks = get_engine().extract_blocks(image)
    good = [b for b in blocks if b["confidence"] > 0.5 and len(b["text"].strip()) >= 4]
    score = sum(len(b["text"].strip()) * b["confidence"] for b in good)
    aspects = []
    for b in good:
        x1, y1, x2, y2 = b["bbox"]
        if y2 > y1 and x2 > x1:
            aspects.append((x2 - x1) / (y2 - y1))
    median_aspect = statistics.median(aspects) if aspects else 1.0
    return median_aspect, score


def detect_rotation(pdf_path: str) -> int:
    """Return the CCW rotation (0/90/180/270) that makes page 1 upright.

    Step 1: the median box aspect ratio says whether text lines run
            horizontally (page is 0/180) or vertically (page is 90/270).
    Step 2: OCR text_score at the two candidate angles picks the direction
            (the readable one beats the upside-down one).
    """
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        base = pdf[0].render(scale=DETECT_DPI / 72).to_pil()
    finally:
        pdf.close()

    base_aspect, base_score = _block_metrics(base)
    candidates = (0, 180) if base_aspect >= 1.0 else (90, 270)

    scores: dict[int, float] = {}
    for angle in candidates:
        if angle == 0:
            scores[0] = base_score
        else:
            _, scores[angle] = _block_metrics(base.rotate(angle, expand=True))  # PIL = CCW

    best_angle = max(scores, key=scores.get)
    logger.info(
        "masking_core rotation: median_aspect=%.2f candidates=%s scores=%s -> %d deg",
        base_aspect, candidates, {a: round(s) for a, s in scores.items()}, best_angle,
    )
    return best_angle


def correct_rotation(pdf_path: str) -> tuple[str, int]:
    """Detect page rotation; if rotated, write an upright copy of the PDF.

    Returns (path_to_use, applied_angle). applied_angle == 0 means the page
    was already upright and the ORIGINAL path is returned unchanged. A
    non-zero angle means a NEW temp PDF was written — the caller owns it and
    must delete it.
    """
    angle = detect_rotation(pdf_path)
    if angle == 0:
        return pdf_path, 0

    logger.info("masking_core rotation: correcting %s by %d deg CCW", pdf_path, angle)
    src = pdfium.PdfDocument(pdf_path)
    out_doc = fitz.open()
    try:
        for i in range(len(src)):
            img = src[i].render(scale=RENDER_DPI / 72).to_pil().rotate(angle, expand=True)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            w_pt = img.width * 72.0 / RENDER_DPI
            h_pt = img.height * 72.0 / RENDER_DPI
            page = out_doc.new_page(width=w_pt, height=h_pt)
            page.insert_image(page.rect, stream=buf.getvalue())

        fd, out_path = tempfile.mkstemp(suffix="_upright.pdf")
        os.close(fd)
        out_doc.save(out_path)
    finally:
        src.close()
        out_doc.close()

    return out_path, angle

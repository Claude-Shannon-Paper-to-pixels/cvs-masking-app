"""
Whole-sticker coverage: grow past the recognised labels, and find barcodes.
==========================================================================
Label matching (pii_extractor) only finds lines whose label it knows, e.g.
"Name:" and "DOB:". A patient sticker also carries lines it may not know
("WARD3/301-A", "Reg Date:", a doctor line) and a barcode that encodes the
MRN / IC — OCR never sees that at all. Redacting only the recognised lines
left the rest of the sticker readable.

This module, per page:
  1. grow_sticker() — starting from the recognised field boxes, pulls in the
     OCR lines that belong to the same sticker: stacked in the same column
     (left edges aligned, no gap between lines) or continuing the same row
     (Sex/Age to the right of PRN). It never jumps a wide gap, so a form
     title beside the sticker is not swallowed.
  2. find_codes() — looks for 1D barcodes and QR / DataMatrix codes in a
     small window around the sticker ONLY. Item barcodes elsewhere on the
     page (consignment labels, charge stickers) are the billing content and
     must stay readable, so codes are never searched page-wide.

All coordinates are pixels at PII_DPI, as everywhere in masking_core.
"""

import numpy as np

Box = tuple[int, int, int, int]

# ── Growth limits (pixels at 200 DPI; a sticker line is ~30 px tall) ─────────
_COL_ALIGN_PX = 15       # left edges this close = same column
_ROW_OVERLAP = 0.5       # share this much height = same row
_ROW_GAP_RIGHT_PX = 100  # next cell on the row (Sex/Age after PRN ≈ 70 px)
_ROW_GAP_LEFT_PX = 40    # stricter to the left: form titles sit there
_LINE_GAP_FRAC = 0.6     # stacked lines may be this fraction of a line apart
_MAX_BLOCK_W_PX = 700    # a sticker line is never wider than this
_MAX_MEMBERS = 30        # safety cap per page

# ── Code search ──────────────────────────────────────────────────────────────
_CODE_WINDOW_PX = 60     # look this far around the sticker for its barcode


def _row_overlap(a: Box, b: Box) -> float:
    inter = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    h = min(a[3] - a[1], b[3] - b[1])
    return inter / h if h > 0 else 0.0


def _belongs(m: Box, b: Box) -> bool:
    """True if OCR line `b` continues the sticker that member line `m` is in."""
    if _row_overlap(m, b) >= _ROW_OVERLAP:
        right_gap = b[0] - m[2]
        left_gap = m[0] - b[2]
        if -5 <= right_gap <= _ROW_GAP_RIGHT_PX or -5 <= left_gap <= _ROW_GAP_LEFT_PX:
            return True
    if abs(b[0] - m[0]) <= _COL_ALIGN_PX:
        line_h = min(m[3] - m[1], b[3] - b[1])
        v_gap = max(b[1] - m[3], m[1] - b[3])
        if v_gap <= _LINE_GAP_FRAC * line_h:
            return True
    return False


def grow_sticker(seed_boxes: list[Box], blocks: list[dict]) -> list[Box]:
    """OCR line boxes that belong to the same sticker(s) as `seed_boxes`.

    Returns only the ADDED boxes (seeds excluded).
    """
    members = [tuple(b) for b in seed_boxes]
    seeds = set(members)
    pool = [tuple(b["bbox"]) for b in blocks
            if b["text"].strip() and b["bbox"][2] - b["bbox"][0] <= _MAX_BLOCK_W_PX]
    pool = [b for b in pool if b not in seeds]
    grew = True
    while grew and len(members) < _MAX_MEMBERS:
        grew = False
        for b in list(pool):
            if any(_belongs(m, b) for m in members):
                members.append(b)
                pool.remove(b)
                grew = True
    return [m for m in members if m not in seeds]


def _is_code(blob: np.ndarray) -> bool:
    """`blob` is a 0/1 ink crop of one connected component."""
    h, w = blob.shape
    if h < 8 or w < 20:
        return False
    fill = float(blob.mean())
    if fill > 0.85:                     # solid fill = a redaction box, not a code
        return False
    row = blob[h // 2].astype(np.int8)
    h_trans = int(np.abs(np.diff(row)).sum())
    # 1D barcode: bars run the full height, lots of light/dark changes across.
    # Text lines measure ≤0.30 full-height columns; real stickers 0.45–1.00.
    cov = blob.mean(axis=0)
    inked = int((cov > 0).sum())
    full = int((cov >= 0.75).sum()) / max(inked, 1)
    if w >= 2 * h and h_trans >= 40 and full >= 0.35:
        return True
    # 2D code (QR / DataMatrix): squarish, half-inked, busy in both directions.
    col = blob[:, w // 2].astype(np.int8)
    v_trans = int(np.abs(np.diff(col)).sum())
    if (20 <= h and 0.6 <= w / h <= 1.6 and 0.3 <= fill <= 0.8
            and h_trans >= 8 and v_trans >= 8):
        return True
    return False


def find_codes(page_img, sticker: Box) -> list[Box]:
    """Barcode / QR boxes in a small window around one sticker box."""
    import cv2

    gray = np.asarray(page_img.convert("L"))
    H, W = gray.shape
    m = _CODE_WINDOW_PX
    x0, y0 = max(0, int(sticker[0]) - m), max(0, int(sticker[1]) - m)
    x1, y1 = min(W, int(sticker[2]) + m), min(H, int(sticker[3]) + m)
    if x1 - x0 < 20 or y1 - y0 < 8:
        return []
    crop = gray[y0:y1, x0:x1]
    _, ink = cv2.threshold(crop, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Close small gaps so a barcode's bars (or a QR's modules) form one blob.
    merged = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 9), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(merged, connectivity=8)
    out: list[Box] = []
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        if _is_code(ink[y:y + h, x:x + w]):
            out.append((x0 + int(x), y0 + int(y), x0 + int(x + w), y0 + int(y + h)))
    return out

"""
PDF masking / redaction — make a document safe for cloud extraction.
=====================================================================
Given the PII bounding boxes from pii_extractor, this stage:
  1. TRUE-REDACTS each box — `apply_redactions()` permanently deletes the
     underlying text/image content, it does not merely draw a black box.
  2. Optionally crops every page to the item region.

The output is a masked PDF that contains no patient PII; find_leaked_pii()
then re-reads it (OCR) to prove that.

Coordinate conversion: pii_extractor measures boxes in pixels at PII_DPI.
pypdfium2 renders at scale = dpi/72 with a top-left origin, and PyMuPDF's API
also uses a top-left origin — so `point = pixel * 72 / dpi`, no Y-flip.

Page rotation: pypdfium2 renders the page as it is *visually displayed* (it
bakes in the page's /Rotate flag), so the PII bboxes are in that upright/visual
space. PyMuPDF, however, places redaction rectangles in the page's *unrotated*
coordinate system. Phone-photo PDFs commonly carry /Rotate 90/270, so we map
every visual rectangle into unrotated page space via `page.derotation_matrix`
before redacting/cropping. For an unrotated page that matrix is the identity,
so this is a no-op for the scanned forms that already worked.
"""

import logging

try:                       # PyMuPDF ≥1.24 exposes the `pymupdf` name
    import pymupdf as fitz
except ImportError:        # older installs only expose `fitz`
    import fitz

logger = logging.getLogger(__name__)

# Redaction boxes are expanded by this many points so OCR-tight boxes fully
# cover the glyphs (ascenders/descenders, anti-aliased edges).
_REDACT_PAD_PT = 2.0


def _px_to_pt(value: float, dpi: int) -> float:
    return value * 72.0 / dpi


def mask_pdf(
    src_pdf_path: str,
    redaction_boxes: list[dict],
    out_path: str,
    crop_region: tuple[float, float, float, float] | None = None,
    pii_dpi: int = 200,
) -> str:
    """Redact PII boxes (and optionally crop) and write a masked PDF.

    Args:
        src_pdf_path:    the original PDF.
        redaction_boxes: [{"page": int, "bbox_px": (x0,y0,x1,y1)}] in pixels at `pii_dpi`.
        out_path:        where to write the masked PDF.
        crop_region:     (x0,y0,x1,y1) fractional crop kept per page; None / full
                         page = no crop.
        pii_dpi:         DPI the bbox pixels were measured at.

    Returns:
        out_path.
    """
    doc = fitz.open(src_pdf_path)
    try:
        # ── 1. Redact PII boxes ───────────────────────────────────────────────
        pages_with_redactions: set[int] = set()
        for box in redaction_boxes:
            page_idx = box["page"]
            if page_idx < 0 or page_idx >= doc.page_count:
                logger.warning("masking_core mask: redaction page %d out of range", page_idx)
                continue
            page = doc[page_idx]
            x0, y0, x1, y1 = box["bbox_px"]
            # Visual rect (matches the pypdfium2 render the bbox was measured on)…
            rect = fitz.Rect(
                _px_to_pt(x0, pii_dpi) - _REDACT_PAD_PT,
                _px_to_pt(y0, pii_dpi) - _REDACT_PAD_PT,
                _px_to_pt(x1, pii_dpi) + _REDACT_PAD_PT,
                _px_to_pt(y1, pii_dpi) + _REDACT_PAD_PT,
            )
            # …mapped into the page's unrotated space (identity if /Rotate == 0).
            rect = (rect * page.derotation_matrix).normalize()
            rect = rect & (page.rect * page.derotation_matrix)  # clamp to the page
            if rect.is_empty:
                continue
            page.add_redact_annot(rect, fill=(0, 0, 0))
            pages_with_redactions.add(page_idx)

        for page_idx in pages_with_redactions:
            # apply_redactions() permanently removes the covered content.
            doc[page_idx].apply_redactions()

        # ── 2. Crop to the item region ────────────────────────────────────────
        if crop_region and crop_region != (0.0, 0.0, 1.0, 1.0):
            fx0, fy0, fx1, fy1 = crop_region
            for page in doc:
                r = page.rect  # visual (rotation-applied) page dimensions
                crop = fitz.Rect(
                    r.x0 + fx0 * r.width,
                    r.y0 + fy0 * r.height,
                    r.x0 + fx1 * r.width,
                    r.y0 + fy1 * r.height,
                )
                # set_cropbox expects unrotated coords (identity if /Rotate == 0).
                crop = (crop * page.derotation_matrix).normalize()
                crop = crop & (r * page.derotation_matrix)
                if not crop.is_empty:
                    page.set_cropbox(crop)

        # ── 3. Write ──────────────────────────────────────────────────────────
        # garbage=4 + deflate ensures redacted content is truly gone from the file.
        doc.save(out_path, garbage=4, deflate=True)
        logger.info(
            "masking_core mask: %s -> %s (%d boxes redacted on %d pages, crop=%s)",
            src_pdf_path, out_path, len(redaction_boxes),
            len(pages_with_redactions), crop_region,
        )
        return out_path
    finally:
        doc.close()


def _ocr_pdf_text(pdf_path: str, dpi: int = 200) -> str:
    """OCR every page of a PDF and return all recognized text joined."""
    import pypdfium2 as pdfium
    from masking_core.ocr_engine import get_engine

    engine = get_engine()
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        texts: list[str] = []
        for i in range(len(pdf)):
            image = pdf[i].render(scale=dpi / 72).to_pil()
            texts.extend(b["text"] for b in engine.extract_blocks(image))
        return " ".join(texts)
    finally:
        pdf.close()


def find_leaked_pii(
    masked_pdf_path: str,
    pii_values: list[str],
    ocr_fallback: bool = True,
) -> list[str]:
    """Privacy assertion: return any PII value still present in the masked PDF.

    A correct mask returns an empty list. Used by tests and by the orchestrator
    as a safety gate before a document is sent to the cloud.

    KCM documents are scans/photos — image-only PDFs with no text layer — so a
    text-layer check alone is vacuous. When the text layer is empty, this
    OCRs the masked PDF and checks the recognized text, which is the only true
    verification that the redaction removed the PII *pixels*.
    """
    doc = fitz.open(masked_pdf_path)
    try:
        text_layer = "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()

    haystack = text_layer.upper()
    if ocr_fallback and len(text_layer.strip()) < 20:
        haystack += "\n" + _ocr_pdf_text(masked_pdf_path).upper()

    leaked = []
    for value in pii_values:
        v = (value or "").strip().upper()
        if len(v) >= 3 and v in haystack:
            leaked.append(value)
    return leaked


def find_leaked_codes(masked_pdf_path: str, sticker_areas: list[dict],
                      dpi: int = 200) -> list[int]:
    """Privacy assertion for barcodes: return the pages (0-based) where a
    barcode / QR code is still visible next to a patient sticker.

    OCR cannot read a barcode, so find_leaked_pii() would pass a page whose
    sticker barcode (which encodes the MRN / IC) was left uncovered. Only the
    sticker areas are checked: item barcodes elsewhere on the page are the
    billing content and are meant to stay.
    """
    import pypdfium2 as pdfium
    from masking_core.sticker import find_codes

    by_page: dict[int, list[tuple]] = {}
    for a in sticker_areas:
        by_page.setdefault(a["page"], []).append(tuple(a["bbox_px"]))
    leaked: list[int] = []
    pdf = pdfium.PdfDocument(masked_pdf_path)
    try:
        for page_idx, areas in sorted(by_page.items()):
            if not 0 <= page_idx < len(pdf):
                continue
            image = pdf[page_idx].render(scale=dpi / 72).to_pil()
            if any(find_codes(image, area) for area in areas):
                leaked.append(page_idx)
    finally:
        pdf.close()
    return leaked

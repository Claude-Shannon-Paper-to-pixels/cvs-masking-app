"""
Local PII extraction with bounding boxes.
==========================================
Runs the LOCAL RapidOCR engine over a document and returns, for EVERY
occurrence of each PII field, both its value and its pixel bounding box.

The bounding boxes are the whole point: the masking stage redacts them out
of the PDF before the document is sent to the cloud Llama service.

A scanned page can carry MORE THAN ONE patient block (e.g. two sheets
scanned together). The extractor therefore finds every occurrence — not just
the first — and the redaction is computed by spatially CLUSTERING the boxes,
so each patient block gets its own redaction rectangle without painting over
the item area between two blocks.

Redaction modes (set per document type in pii_profiles.py):
  - "block"  — redact one box per spatial cluster of PII fields (robust for
               compact patient stickers, even with partly cut-off labels).
  - "fields" — redact each field's box individually.
"""

from dataclasses import dataclass, field
import logging
import re

import pypdfium2 as pdfium

from masking_core.ocr_engine import get_engine
from masking_core.pii_profiles import PiiField, PiiProfile
from masking_core.sticker import find_codes, grow_sticker

logger = logging.getLogger(__name__)

PII_DPI = 200


def render_page(pdf_path: str, page_index: int = 0, dpi: int = PII_DPI):
    """Render a single PDF page to a PIL image at the given DPI."""
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        if len(pdf) == 0:
            raise ValueError(f"PDF has no pages: {pdf_path}")
        page_index = min(page_index, len(pdf) - 1)
        return pdf[page_index].render(scale=dpi / 72).to_pil()
    finally:
        pdf.close()

# Words that appear as table column headers in KCM forms and must not be
# mistaken for PII values when adjacent to a label such as "NAME".
#
# A blank label (e.g. an empty "WARD:") makes the adjacent-value heuristic reach
# into the items table and grab a column header. If that header is then treated
# as PII, the privacy gate (find_leaked_pii) can never pass — the same header
# recurs in the un-redacted item area, so it always looks "leaked" and the whole
# document fails. We therefore also list the consistent OCR-misreads of these
# headers seen on scanned/photographed KCM forms (mirroring the misread label
# variants in pii_profiles.py): QTY→OTY/QTV/OTV, UOM→OUM/UOH, DATE→OATE.
_FORM_COLUMN_HEADERS: frozenset[str] = frozenset({
    "QTY", "QUANTITY", "DATE", "ITEM", "ITEMS", "CODE", "DESCRIPTION",
    "AMOUNT", "UNIT", "UOM", "TOTAL", "PRICE", "RATE", "NO", "NUMBER",
    "REMARKS", "CHARGE", "CHARGES", "COST", "NAME", "WARD", "AGE",
    "GENDER", "DOB", "MRN", "ID", "IC",
    # OCR-misread header variants
    "OTY", "QTV", "OTV", "OUM", "UOH", "OATE", "DUM",
})

# A value block must share at least this fraction of its height with the
# label block to count as "on the same row".
_ROW_OVERLAP_MIN = 0.3

# Max distance (px at PII_DPI) an adjacent-value candidate may sit from its
# label. Without a cap, a BLANK label (e.g. "R/N:" left unfilled) has no real
# adjacent value, so the nearest-candidate search reaches past the label's own
# field box and grabs whatever unrelated text happens to share its row —
# observed on the general_ward form: the empty "R/N:" label (left patient box)
# sits at the same row height as "Room Rate (RM): ..." (right-hand box, ~640px
# away), so that printed billing line was captured as the "mrn" value and its
# bounding box then got folded into the redaction cluster — blacking out the
# Room Rate checkboxes before the page ever reached LlamaCloud. A same-field
# label->value gap (printed or handwritten, right of or below the label) is a
# few hundred px at most; this cap is generous for that while excluding a jump
# to a completely different box elsewhere on the page.
_MAX_ADJACENT_GAP_PX = 250

# Block-mode redaction boxes are expanded by this many pixels (at PII_DPI).
_BLOCK_MARGIN_PX = 12

# Field boxes within this many pixels of each other belong to the same
# patient block (sticker lines are stacked ~40px apart at 200 DPI).
_CLUSTER_GAP_PX = 120


@dataclass
class PiiFieldResult:
    field: str                              # logical field name (e.g. "name")
    value: str                              # extracted value text
    page: int                               # 0-based page index
    bbox_px: tuple[int, int, int, int]      # field box in pixels at PII_DPI
    db_column: str | None                   # `patients` column, if any
    secret: bool = True                     # False = context field (ward,
                                            # age/gender): excluded from the
                                            # pre-upload PII-leak assertion.


@dataclass
class PiiResult:
    dpi: int = PII_DPI
    redact_mode: str = "block"
    fields: list[PiiFieldResult] = field(default_factory=list)
    # Rest of each patient sticker beyond the recognised fields:
    # [{"page", "bbox_px", "kind": "text" | "code"}] — unlabelled lines and
    # barcodes / QR codes. Redacted, but carry no value for the leak check.
    sticker_parts: list[dict] = field(default_factory=list)

    def _all_boxes(self) -> list[tuple[int, tuple]]:
        return ([(r.page, r.bbox_px) for r in self.fields]
                + [(p["page"], p["bbox_px"]) for p in self.sticker_parts])

    @property
    def sticker_areas(self) -> list[dict]:
        """One box per patient sticker (fields + parts, unpadded) — where
        find_leaked_codes() re-checks for a readable barcode after masking."""
        by_page: dict[int, list[tuple]] = {}
        for page, bbox in self._all_boxes():
            by_page.setdefault(page, []).append(bbox)
        return [{"page": page, "bbox_px": tuple(c)}
                for page, page_boxes in by_page.items()
                for c in _cluster_boxes(page_boxes, _CLUSTER_GAP_PX)]

    @property
    def redaction_boxes(self) -> list[dict]:
        """Boxes the masking stage must black out, in pixels at `dpi`."""
        if self.redact_mode == "fields":
            return [{"page": page, "bbox_px": bbox} for page, bbox in self._all_boxes()]

        # "block" mode — cluster the field boxes per page, one box per cluster.
        boxes: list[dict] = []
        by_page: dict[int, list[tuple]] = {}
        for page, bbox in self._all_boxes():
            by_page.setdefault(page, []).append(bbox)
        m = _BLOCK_MARGIN_PX
        for page, page_boxes in by_page.items():
            for cluster in _cluster_boxes(page_boxes, _CLUSTER_GAP_PX):
                boxes.append({
                    "page": page,
                    "bbox_px": (cluster[0] - m, cluster[1] - m,
                                cluster[2] + m, cluster[3] + m),
                })
        return boxes

    def patient_values(self) -> dict[str, str]:
        """Field values keyed by `patients` column — first occurrence wins."""
        out: dict[str, str] = {}
        for r in self.fields:
            if r.db_column and r.db_column not in out:
                out[r.db_column] = r.value
        return out

    def secret_values(self) -> list[str]:
        """Values that must be asserted absent from the masked PDF before upload.

        Only patient-identifying fields (secret=True). Non-identifying context
        fields such as ward / age-gender are excluded: their generic values
        also appear in un-redacted page titles and would trip find_leaked_pii
        as a false positive, failing the whole document.
        """
        return [r.value for r in self.fields if r.secret]


# ── Box clustering ────────────────────────────────────────────────────────────

def _boxes_near(a: tuple, b: tuple, gap: int) -> bool:
    """True if boxes overlap or are within `gap` pixels of each other."""
    return not (
        a[0] - gap > b[2] or b[0] - gap > a[2]
        or a[1] - gap > b[3] or b[1] - gap > a[3]
    )


def _cluster_boxes(boxes: list[tuple], gap: int) -> list[list[int]]:
    """Merge boxes into clusters; returns one union box per cluster.

    Two boxes join the same cluster when they are within `gap` pixels — so a
    stacked patient sticker becomes one cluster, while a second, distant
    patient block becomes a separate cluster.
    """
    clusters = [list(b) for b in boxes]
    merged = True
    while merged:
        merged = False
        out: list[list[int]] = []
        for c in clusters:
            for o in out:
                if _boxes_near(c, o, gap):
                    o[0], o[1] = min(o[0], c[0]), min(o[1], c[1])
                    o[2], o[3] = max(o[2], c[2]), max(o[3], c[3])
                    merged = True
                    break
            else:
                out.append(list(c))
        clusters = out
    return clusters


# ── Text helpers ──────────────────────────────────────────────────────────────

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.upper()).strip()


def _label_pattern(label: str) -> str:
    """Regex fragment for a label, tolerant of punctuation and whitespace.

    "ADM NO" -> matches "ADM NO", "ADM. NO", "ADM.NO" — KCM stickers print
    labels like "ADM. NO:".
    """
    return r"[.\s]*".join(re.escape(word) for word in label.split())


def _value_after_label(text: str, label: str) -> str:
    """If `text` is 'LABEL: value', return 'value' (case-insensitive).

    A separator (: or .) is required so 'NAME' does not match 'NAMELESS'.
    """
    m = re.match(rf"^\s*{_label_pattern(label)}\s*[:.：]\s*(.+)$", text, re.I)
    return m.group(1).strip(" :.-|") if m else ""


def _is_pure_label(text: str, label: str) -> bool:
    """True if `text` is just the label (possibly with a trailing separator)."""
    n = _norm(text).rstrip(":.： ")
    return n == _norm(label)


def _row_overlap(a: tuple, b: tuple) -> float:
    inter = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    h = min(a[3] - a[1], b[3] - b[1])
    return inter / h if h > 0 else 0.0


# ── Field location (finds EVERY occurrence) ───────────────────────────────────

def _hits_same_block(fdef: PiiField, blocks: list[dict]) -> list[tuple]:
    """Strategy A: every block of the form 'LABEL: value'."""
    hits = []
    for b in blocks:
        text = b["text"].strip()
        for label in fdef.labels:
            value = _value_after_label(text, label)
            if value:
                hits.append((value, tuple(b["bbox"])))
                break  # one field per block
    return hits


def _adjacent_value(label_block: dict, blocks: list[dict], direction: str):
    """Find the value block next to a pure-label block."""
    lb = label_block["bbox"]
    candidates: list[tuple[float, dict]] = []
    for b in blocks:
        if b is label_block or not b["text"].strip():
            continue
        bb = b["bbox"]
        if direction == "right":
            gap = bb[0] - lb[2]
            if bb[0] >= lb[2] - 5 and gap <= _MAX_ADJACENT_GAP_PX and _row_overlap(lb, bb) >= _ROW_OVERLAP_MIN:
                candidates.append((gap, b))
        else:  # "below"
            gap = bb[1] - lb[3]
            x_overlap = max(0, min(lb[2], bb[2]) - max(lb[0], bb[0]))
            if bb[1] >= lb[3] - 5 and gap <= _MAX_ADJACENT_GAP_PX and x_overlap > 0:
                candidates.append((gap, b))
    if not candidates:
        return None
    candidates.sort(key=lambda c: c[0])
    return candidates[0][1]


def _hits_adjacent_block(fdef: PiiField, blocks: list[dict]) -> list[tuple]:
    """Strategy B: every pure-label block with its value in a neighbour."""
    hits = []
    for b in blocks:
        for label in fdef.labels:
            if _is_pure_label(b["text"], label):
                val_block = _adjacent_value(b, blocks, fdef.value_dir)
                if val_block and val_block["text"].strip():
                    hits.append((val_block["text"].strip(" :.-|"), tuple(val_block["bbox"])))
                break
    return hits


# ── Public API ────────────────────────────────────────────────────────────────

def _page_count(pdf_path: str) -> int:
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        return len(pdf)
    finally:
        pdf.close()


def extract_pii(pdf_path: str, profile: PiiProfile) -> PiiResult:
    """Extract every patient-PII occurrence (values + bounding boxes).

    EVERY page is scanned — a scanned PDF often bundles several sheets, each
    with its own patient block, and all of them must be redacted.
    """
    result = PiiResult(dpi=PII_DPI, redact_mode=profile.redact_mode)
    engine = get_engine()

    for page_idx in range(_page_count(pdf_path)):
        try:
            page_img = render_page(pdf_path, page_idx, PII_DPI)
        except Exception as exc:  # noqa: BLE001 - a bad page must not abort the rest
            logger.warning("masking_core PII: cannot render page %d: %s", page_idx, exc)
            continue

        height = page_img.height
        y_lo = profile.search_band[0] * height
        y_hi = profile.search_band[1] * height

        blocks = engine.extract_blocks(page_img)
        band = [
            b for b in blocks
            if y_lo <= ((b["bbox"][1] + b["bbox"][3]) / 2) <= y_hi
        ]
        band.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))

        page_hits: list[tuple] = []
        for fname, fdef in profile.fields.items():
            seen: set[tuple] = set()
            for value, bbox in _hits_same_block(fdef, band) + _hits_adjacent_block(fdef, band):
                if bbox in seen:
                    continue
                if value.strip().upper() in _FORM_COLUMN_HEADERS:
                    continue
                seen.add(bbox)
                page_hits.append(bbox)
                result.fields.append(PiiFieldResult(
                    field=fname,
                    value=value,
                    page=page_idx,
                    bbox_px=bbox,
                    db_column=fdef.db_column,
                    secret=fdef.secret,
                ))

        if page_hits:
            _add_sticker_parts(result, page_idx, page_img, page_hits, band)

    # Field NAMES only — this app never writes patient values to its logs.
    logger.info(
        "masking_core PII: found %d field occurrence(s) in %s: %s "
        "(+%d unlabelled sticker line(s), %d barcode(s))",
        len(result.fields), pdf_path, sorted({r.field for r in result.fields}),
        sum(p["kind"] == "text" for p in result.sticker_parts),
        sum(p["kind"] == "code" for p in result.sticker_parts),
    )
    return result


def _add_sticker_parts(result: PiiResult, page_idx: int, page_img,
                       hits: list[tuple], blocks: list[dict]) -> None:
    """Extend the located fields to the whole sticker: its other text lines,
    then any barcode / QR code right next to it (never page-wide — item
    barcodes elsewhere are the billing content)."""
    extra = grow_sticker(hits, blocks)
    for bbox in extra:
        result.sticker_parts.append({"page": page_idx, "bbox_px": bbox, "kind": "text"})
    for sticker in _cluster_boxes(hits + extra, _CLUSTER_GAP_PX):
        try:
            codes = find_codes(page_img, tuple(sticker))
        except Exception as exc:  # noqa: BLE001 - the text is still redacted
            logger.warning("masking_core PII: barcode search failed on page %d: %s",
                           page_idx, exc)
            continue
        for bbox in codes:
            result.sticker_parts.append({"page": page_idx, "bbox_px": bbox, "kind": "code"})

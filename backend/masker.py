"""Masking pipeline for the Masking Application (engine: masking_core/):
  rotation fix  →  find the patient label (local RapidOCR)  →  true redaction
  →  re-read the masked PDF and block it if a name / IC is still readable.

Everything here runs on the hospital's own server; nothing leaves it.
"""

import logging
import os
import re
import shutil
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:  # older installs only expose `fitz`
    import fitz

from backend import store
from masking_core.pdf_masker import find_leaked_codes, find_leaked_pii, mask_pdf
from masking_core.pii_extractor import PII_DPI, extract_pii
from masking_core.pii_profiles import build_profile
from masking_core.rotation import correct_rotation

logger = logging.getLogger(__name__)

FIELD_LABELS = {
    "name": "name", "id_no": "IC number", "mrn": "MRN", "adm_no": "admission no.",
    "ward": "ward", "age_gender": "age/gender", "dob": "date of birth", "address": "address",
    "adm_date": "admission date",
}


def work_path(upload: dict) -> str:
    """The upright copy masking works from (the original if no rotation was needed)."""
    p = Path(upload["original_path"])
    upright = p.with_name(p.stem + "_upright.pdf")
    return str(upright) if upright.exists() else str(p)


def clean_mrn(value: str | None) -> str:
    v = re.sub(r"\s+", "", (value or "")).upper().strip(":.-|")
    return v if re.fullmatch(r"[A-Z0-9-]{2,20}", v) else ""


def _extra_boxes_px(pdf_path: str, boxes: list[dict]) -> list[dict]:
    """Staff-drawn boxes (fractions of the visible page) → pixels at PII_DPI."""
    out = []
    doc = fitz.open(pdf_path)
    try:
        for b in boxes:
            i = int(b["page"])
            if not 0 <= i < doc.page_count:
                continue
            r = doc[i].rect  # visual (rotation-applied) size in points
            k = PII_DPI / 72.0
            out.append({"page": i, "bbox_px": (
                b["x0"] * r.width * k, b["y0"] * r.height * k,
                b["x1"] * r.width * k, b["y1"] * r.height * k,
            )})
    finally:
        doc.close()
    return out


def run_masking(upload_id: str) -> None:
    """Mask one upload and record the outcome. Never raises.

    Uses the label wordings saved on the upload row, so a job re-run after a
    restart (no session at hand) still looks for e.g. "NAMA PESAKIT"."""
    upload = store.get_upload(upload_id)
    if not upload or not upload.get("original_path"):
        return
    pii_labels = upload.get("pii_labels")
    original = upload["original_path"]
    masked = str(Path(original).with_name(Path(original).stem + "_masked.pdf"))
    tmp_rotated = None
    try:
        src = work_path(upload)
        if src == original:
            rotated, rotation = correct_rotation(original)
            if rotation and rotated != original:
                upright = str(Path(original).with_name(Path(original).stem + "_upright.pdf"))
                shutil.move(rotated, upright)
                src = upright
            elif rotated != original:
                tmp_rotated = rotated

        profile = build_profile(pii_labels)
        pii = extract_pii(src, profile)
        boxes = pii.redaction_boxes + _extra_boxes_px(src, upload.get("extra_boxes") or [])
        mask_pdf(src, boxes, masked, pii_dpi=pii.dpi)
        leaked = find_leaked_pii(masked, pii.secret_values())
        leaked_code_pages = find_leaked_codes(masked, pii.sticker_areas, dpi=pii.dpi)

        doc = fitz.open(masked)
        page_count = doc.page_count
        doc.close()

        found = sorted({f.field for f in pii.fields}
                       | ({"barcode"} if any(p["kind"] == "code" for p in pii.sticker_parts) else set()))
        detected = clean_mrn(pii.patient_values().get("mrn"))
        if leaked or leaked_code_pages:
            # Name which FIELDS leaked, never their values.
            leaked_fields = sorted({
                FIELD_LABELS.get(f.field, f.field) for f in pii.fields if f.value in leaked
            }) + (["barcode on page " + ", ".join(str(i + 1) for i in leaked_code_pages)]
                  if leaked_code_pages else [])
            status = "blocked"
            message = (
                "Patient details are still readable after masking ("
                + ", ".join(leaked_fields)
                + "). Black out the area by hand, then it will be checked again."
            )
        elif not found:
            status = "ready"
            message = (
                "No patient label was found on this document. Check every page "
                "carefully and black out any patient details before sending."
            )
        elif missing := [lbl for key, lbl in (("name", "name"), ("mrn", "MRN")) if key not in found]:
            # A partly-read label: whatever wasn't located wasn't blacked out.
            status = "ready"
            message = (
                f"The patient's {' and '.join(missing)} could not be found on the label. "
                "Check every page carefully and black out any patient details before sending."
            )
        else:
            status = "ready"
            message = ""
        store.update_upload(
            upload_id,
            masked_path=masked,
            page_count=page_count,
            status=status,
            message=message,
            fields_found=found,
            mrn_detected=detected,
            # Keep a staff correction; otherwise pre-fill the detected MRN.
            mrn=upload.get("mrn") or detected,
        )
        logger.info("masking: %s → %s (%d page(s), fields=%s)", upload_id, status, page_count, found)
    except Exception as exc:  # noqa: BLE001
        logger.exception("masking failed for %s", upload_id)
        store.update_upload(upload_id, status="error",
                            message=f"Masking failed: {exc.__class__.__name__}. Try again or re-upload.")
    finally:
        if tmp_rotated and os.path.exists(tmp_rotated):
            os.unlink(tmp_rotated)

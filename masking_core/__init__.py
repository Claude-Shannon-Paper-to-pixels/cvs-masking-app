"""
masking_core — the Masking Application's own PII masking engine.
=================================================================
Everything that finds and removes patient details, running 100% locally:

  rotation.py       straighten sideways / upside-down scans
  ocr_engine.py     local OCR (RapidOCR + ONNX Runtime, PP-OCRv5 mobile models)
  pii_profiles.py   which patient labels to look for ("NAME:", "MRN:", ...)
  pii_extractor.py  find every patient label + value and its position
  pdf_masker.py     permanently remove those areas, then re-read the result
                    to prove nothing readable is left (leak check)

No network calls, no database. Originally taken from the main portal's
services/doc_router (commit 80464d1, 2026-10-19); this copy is now maintained
here, independently.
"""

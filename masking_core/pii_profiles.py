"""
Which patient labels to look for.
==================================
The patient block on a hospital form is a printed sticker / header whose
position varies by form. Rather than guess where it is, the WHOLE page is
searched — labels such as "NAME:" and "MRN:" are specific enough — and the
union of all located fields is redacted ("block" mode), which covers the whole
sticker even when individual labels are partly cut off.

Hospitals word labels differently ("NAMA PESAKIT", "PATIENT:"). Extra wordings
come from the main portal (Configuration → Patient Label Wordings + Document
Types) with the login, or from MG_EXTRA_PII_LABELS in test mode, and are added
on top of the standard set by build_profile().
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class PiiField:
    labels: tuple[str, ...]       # label text variants printed before the value
    value_dir: str = "right"      # value position vs label: "right" | "below"
    db_column: str | None = None  # patient attribute this maps to (e.g. "mrn")
    secret: bool = True           # True = patient-identifying: must be unreadable
                                  # after masking (leak check). False = context
                                  # field (ward, age/gender): still masked, but
                                  # not leak-checked — generic values like
                                  # "GENERAL WARD" also appear in page titles
                                  # and would fail every document.


@dataclass
class PiiProfile:
    doc_type: str
    # fractional y-range of each page to search (full page = robust)
    search_band: tuple[float, float] = (0.0, 1.0)
    # "block" = one box per cluster of located fields; "fields" = per-field boxes
    redact_mode: str = "block"
    # fractional crop kept per page (x0,y0,x1,y1); full page = no crop
    item_region: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    fields: dict[str, PiiField] = field(default_factory=dict)


def _standard_pii_fields() -> dict[str, PiiField]:
    """Standard patient header fields.

    Labels match case-insensitively with tolerant punctuation/whitespace
    ("ADM. NO:", "ADM NO :", "ADMNO:"). OCR-misread variants are included
    because stickers at the page edge produce consistent misreads:
      NAME → VAME/JAME/AME, ID NO → DNO, AGE/GENDER → GE/GENDER,
      ADM NO → DM NO, WARD → VARD.
    Lines with no known label (e.g. "WARD3/301-A") and the sticker's barcode
    are covered by sticker.py, which grows the redaction to the whole sticker.
    """
    return {
        "name":       PiiField(("NAME", "PATIENT NAME", "PATIENT'S NAME", "PATIENT’S NAME",
                                "PATIENTS NAME", "VAME", "JAME", "AME"), db_column="name"),
        "id_no":      PiiField(("ID NO", "IC NO", "NRIC", "I/C NO", "IC", "I/C",
                                "DNO", "D NO", "D.NO"), db_column="id_no"),
        "mrn":        PiiField(("MRN", "MRN NO", "R/N", "RN NO", "R N",
                                "PRN", "PRN NO"), db_column="mrn"),
        "adm_no":     PiiField(("ADM NO", "ADMISSION NO", "ADM",
                                "DM NO", "DM.NO", "DM. NO",
                                "VISIT NO", "VISIT"), db_column="adm_no"),
        "ward":       PiiField(("WARD", "VARD", "WARD/BED", "WARD / BED", "WARD NO",
                                "BED", "BED NO"), db_column="ward", secret=False),
        "age_gender": PiiField(("AGE/GENDER", "AGE GENDER", "AGE / GENDER",
                                "GE/GENDER", "GE GENDER", "GE / GENDER",
                                "SEX/AGE", "SEX / AGE", "AGE/SEX", "AGE / SEX",
                                "AGE", "SEX", "GENDER"),
                               db_column="age_gender", secret=False),
        "dob":        PiiField(("DOB", "DATE OF BIRTH", "BIRTHDAY"), db_column="dob"),
        "address":    PiiField(("ADDRESS", "ADDR"), db_column="address"),
        # Admission / registration date: masked, not leak-checked (a date
        # alone also appears in the form body, e.g. the procedure date).
        "adm_date":   PiiField(("ADM DATE", "ADMISSION DATE", "REG DATE",
                                "REGISTRATION DATE", "REG. DATE"), secret=False),
    }


def standard_labels() -> dict[str, tuple[str, ...]]:
    """Built-in label wordings per standard field."""
    return {name: f.labels for name, f in _standard_pii_fields().items()}


def _add_labels(profile: PiiProfile, extra_pii_labels: dict | None) -> PiiProfile:
    """Append extra label variants per field (in place). An unknown field name
    becomes its own secret field."""
    for field_name, labels in (extra_pii_labels or {}).items():
        extra = tuple(str(l).strip().upper() for l in (labels or []) if str(l).strip())
        if not extra:
            continue
        base = profile.fields.get(field_name)
        if base:
            profile.fields[field_name] = PiiField(
                labels=base.labels + tuple(l for l in extra if l not in base.labels),
                value_dir=base.value_dir, db_column=base.db_column, secret=base.secret,
            )
        else:
            profile.fields[field_name] = PiiField(labels=extra)
    return profile


def build_profile(extra_pii_labels: dict | None = None) -> PiiProfile:
    """The standard full-page / block-redact profile plus extra label wordings."""
    return _add_labels(
        PiiProfile(doc_type="masking_app", fields=_standard_pii_fields()),
        extra_pii_labels,
    )

import math

import fitz
import regex
from django.conf import settings

from apps.parser_api.models import ParseJob


class ParseRequestError(Exception):
    def __init__(self, message, status=400):
        self.message = message
        self.status = status
        super().__init__(message)


def _is_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def validate_options(mode, output_format, parse_config):
    valid_modes = {choice[0] for choice in ParseJob.Mode.choices}
    valid_formats = {choice[0] for choice in ParseJob.OutputFormat.choices}
    if mode not in valid_modes:
        raise ParseRequestError("mode must be one of: auto, rules, zones.")
    if output_format not in valid_formats:
        raise ParseRequestError("output_format must be JSON or MARKDOWN.")
    if mode in (ParseJob.Mode.RULES, ParseJob.Mode.ZONES) and output_format != "JSON":
        raise ParseRequestError("rules and zones modes only support JSON output.")
    if not isinstance(parse_config, dict):
        raise ParseRequestError("parse_config must be a JSON object.")

    if mode == ParseJob.Mode.RULES:
        rules = parse_config.get("rules")
        if not isinstance(rules, dict) or not rules:
            raise ParseRequestError('rules mode requires parse_config={"rules": {...}}.')
        if len(rules) > 20:
            raise ParseRequestError("A maximum of 20 regex rules is allowed.")
        for field, pattern in rules.items():
            if not isinstance(field, str) or not field:
                raise ParseRequestError("Rule field names must be non-empty strings.")
            if not isinstance(pattern, str) or not pattern or len(pattern) > 200:
                raise ParseRequestError("Each regex rule must contain 1 to 200 characters.")
            try:
                regex.compile(pattern)
            except regex.error as exc:
                raise ParseRequestError(f"Invalid regex for rule '{field}'.") from exc

    if mode == ParseJob.Mode.ZONES:
        zones = parse_config.get("zones")
        if not isinstance(zones, dict) or not zones:
            raise ParseRequestError('zones mode requires parse_config={"zones": {...}}.')
        for field, zone in zones.items():
            if not isinstance(field, str) or not field:
                raise ParseRequestError("Zone field names must be non-empty strings.")
            if not isinstance(zone, dict):
                raise ParseRequestError(f"Zone '{field}' must be an object.")
            page_number = zone.get("page")
            bbox = zone.get("bbox")
            if (
                not isinstance(page_number, int)
                or isinstance(page_number, bool)
                or page_number < 1
            ):
                raise ParseRequestError(f"Zone '{field}' page must be a positive integer.")
            if (
                not isinstance(bbox, list)
                or len(bbox) != 4
                or any(not _is_finite_number(value) for value in bbox)
            ):
                raise ParseRequestError(f"Zone '{field}' bbox must contain four finite numbers.")
            x0, y0, x1, y1 = bbox
            if x0 >= x1 or y0 >= y1:
                raise ParseRequestError(f"Zone '{field}' bbox must have positive width and height.")


def inspect_pdf(file_bytes, mode, output_format, parse_config):
    if not file_bytes.startswith(b"%PDF-"):
        raise ParseRequestError("Uploaded file must begin with the %PDF- signature.")

    try:
        document = fitz.open(stream=file_bytes, filetype="pdf")
    except (fitz.FileDataError, fitz.EmptyFileError, RuntimeError) as exc:
        raise ParseRequestError("The uploaded PDF is corrupted or unreadable.") from exc

    try:
        if document.needs_pass:
            raise ParseRequestError("Password-protected PDFs are not supported.")
        page_count = document.page_count
        if page_count < 1:
            raise ParseRequestError("The PDF must contain at least one page.")
        if page_count > settings.MAX_PDF_PAGES:
            raise ParseRequestError(
                f"PDFs may contain at most {settings.MAX_PDF_PAGES} pages."
            )

        validate_options(mode, output_format, parse_config)
        if mode == ParseJob.Mode.ZONES:
            for field, zone in parse_config["zones"].items():
                if zone["page"] > page_count:
                    raise ParseRequestError(
                        f"Zone '{field}' page exceeds the PDF page count."
                    )
                page_rect = document[zone["page"] - 1].rect
                x0, y0, x1, y1 = zone["bbox"]
                if x0 < 0 or y0 < 0 or x1 > page_rect.width or y1 > page_rect.height:
                    raise ParseRequestError(
                        f"Zone '{field}' bbox must be inside its page boundaries."
                    )
        return page_count
    finally:
        document.close()

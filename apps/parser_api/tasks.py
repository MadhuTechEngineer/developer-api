import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import fitz
import regex
from celery import shared_task
from celery.signals import worker_ready
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.billing.services import fail_job, settle_job
from apps.parser_api.models import ParseJob, WebhookDelivery, WebhookEndpoint

logger = logging.getLogger(__name__)
WEBHOOK_RETRY_DELAYS = (60, 300, 900)
WORKER_LEASE = timedelta(minutes=30)
WEBHOOK_DELIVERY_LEASE = timedelta(seconds=30)


class UnsupportedScannedPdf(Exception):
    pass


def _clean_table(table):
    return [
        ["" if cell is None else " ".join(str(cell).split()) for cell in row]
        for row in table
    ]


def _markdown_table(table):
    if not table:
        return ""
    rows = [[cell.replace("|", r"\|") for cell in row] for row in table]
    width = max(len(row) for row in rows)
    normalized = [row + [""] * (width - len(row)) for row in rows]
    header = normalized[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in normalized[1:])
    return "\n".join(lines)


def _extract_auto(document, output_format):
    pages = []
    markdown_sections = []
    credits_charged = 0
    for page_number, page in enumerate(document, start=1):
        text = page.get_text("text").strip()
        if not text:
            raise UnsupportedScannedPdf(
                "Scanned or image-only pages are not supported; no credits were charged."
            )
        found_tables = page.find_tables()
        tables = [_clean_table(table.extract()) for table in found_tables.tables]
        credits_charged += 2 if tables else 1
        pages.append({"page": page_number, "text": text, "tables": tables})
        if output_format == ParseJob.OutputFormat.MARKDOWN:
            section = [f"## Page {page_number}", text]
            section.extend(
                f"### Table {table_number}\n{_markdown_table(table)}"
                for table_number, table in enumerate(tables, start=1)
            )
            markdown_sections.append("\n\n".join(section))

    if output_format == ParseJob.OutputFormat.MARKDOWN:
        return {"markdown": "\n\n".join(markdown_sections)}, credits_charged
    return {"pages": pages}, credits_charged


def _extract_rules(document, parse_config):
    text_pages = []
    for page in document:
        text = page.get_text("text").strip()
        if not text:
            raise UnsupportedScannedPdf(
                "Scanned or image-only pages are not supported; no credits were charged."
            )
        text_pages.append(text)

    full_text = "\n".join(text_pages)
    extracted = {}
    for field, pattern in parse_config["rules"].items():
        try:
            matches = regex.finditer(pattern, full_text, timeout=0.1)
            values = []
            for match in matches:
                if match.groupdict():
                    values.append(match.groupdict())
                elif match.lastindex:
                    groups = match.groups()
                    values.append(groups[0] if len(groups) == 1 else list(groups))
                else:
                    values.append(match.group(0))
            extracted[field] = values
        except TimeoutError as exc:
            raise ValueError(f"Regex rule '{field}' exceeded its execution time limit.") from exc
    return {"extracted_rules": extracted}


def _extract_zones(document, parse_config):
    extracted = {}
    for field, zone in parse_config["zones"].items():
        page = document[zone["page"] - 1]
        rect = fitz.Rect(zone["bbox"])
        extracted[field] = page.get_text("text", clip=rect).strip()
    return {"extracted_zones": extracted}


def _parse_document(job, file_path):
    document = fitz.open(file_path)
    try:
        if document.needs_pass:
            raise ValueError("Password-protected PDFs are not supported.")
        if any(not page.get_text("text").strip() for page in document):
            raise UnsupportedScannedPdf(
                "Scanned or image-only pages are not supported; all reserved credits were refunded."
            )
        if job.mode == ParseJob.Mode.AUTO:
            return _extract_auto(document, job.output_format)
        if job.mode == ParseJob.Mode.RULES:
            return _extract_rules(document, job.parse_config), job.page_count
        return _extract_zones(document, job.parse_config), job.page_count
    finally:
        document.close()


def _claim_job(job_id):
    with transaction.atomic():
        job = ParseJob.objects.select_for_update().get(pk=job_id)
        if job.status in (ParseJob.Status.COMPLETED, ParseJob.Status.FAILED):
            return None, "terminal"
        now = timezone.now()
        if (
            job.status == ParseJob.Status.PROCESSING
            and job.locked_until is not None
            and job.locked_until > now
        ):
            return job, "locked"
        was_processing = job.status == ParseJob.Status.PROCESSING
        job.status = ParseJob.Status.PROCESSING
        job.started_at = job.started_at or now
        job.locked_until = now + WORKER_LEASE
        if was_processing:
            job.retry_count += 1
        job.save(
            update_fields=[
                "status",
                "started_at",   
                "locked_until",
                "retry_count",
                "updated_at",
            ]
        )
        return job, "claimed"


def _terminal_event(job_id, status):
    event_type = f"parse.{status.lower()}"
    event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"developer-api:{job_id}:{event_type}"))
    job = ParseJob.objects.get(pk=job_id)
    payload = {
        "event_id": event_id,
        "event_type": event_type,
        "created_at": (
            job.completed_at or job.failed_at or timezone.now()
        ).isoformat(),
        "job_id": str(job.id),
        "status": job.status,
    }
    if job.status == ParseJob.Status.COMPLETED:
        payload["result"] = job.extracted_data
    else:
        payload["error"] = job.error_message

    for endpoint in WebhookEndpoint.objects.filter(user=job.user, is_active=True):
        deliver_webhook.apply_async(
            args=[str(endpoint.id), str(job.id), event_id, json.dumps(payload, ensure_ascii=False)]
        )


def _cleanup_orphaned_uploads():
    upload_dir = Path(settings.MEDIA_ROOT) / "uploads"
    if not upload_dir.exists():
        return
    cutoff = timezone.now() - timedelta(hours=1)
    for path in upload_dir.glob("*.pdf"):
        try:
            modified_at = datetime.fromtimestamp(
                path.stat().st_mtime, tz=timezone.get_current_timezone()
            )
        except FileNotFoundError:
            continue
        if modified_at >= cutoff:
            continue
        job_id = path.stem
        try:
            uuid.UUID(job_id)
        except ValueError:
            path.unlink(missing_ok=True)
            continue
        active = ParseJob.objects.filter(
            pk=job_id,
            status__in=[ParseJob.Status.PENDING, ParseJob.Status.PROCESSING],
        ).exists()
        if not active:
            path.unlink(missing_ok=True)


@worker_ready.connect
def cleanup_uploads_on_worker_start(sender=None, **kwargs):
    _cleanup_orphaned_uploads()


@shared_task(bind=True, ignore_result=True, name="parser_api.process_parse_job")
def process_parse_job(self, job_id):
    _cleanup_orphaned_uploads()
    job, claim_state = _claim_job(job_id)
    if claim_state == "terminal":
        return
    if claim_state == "locked":
        delay = max(1, int((job.locked_until - timezone.now()).total_seconds()))
        raise self.retry(countdown=delay, max_retries=5)

    file_path = Path(settings.MEDIA_ROOT) / job.file_path
    try:
        extracted_data, credits_charged = _parse_document(job, file_path)
        if settle_job(job.id, extracted_data, credits_charged):
            _terminal_event(job.id, ParseJob.Status.COMPLETED)
    except UnsupportedScannedPdf as exc:
        if fail_job(job.id, str(exc)):
            _terminal_event(job.id, ParseJob.Status.FAILED)
    except (ValueError, fitz.FileDataError, fitz.EmptyFileError) as exc:
        logger.info("PDF parse job %s rejected during worker processing: %s", job.id, exc)
        if fail_job(job.id, str(exc)):
            _terminal_event(job.id, ParseJob.Status.FAILED)
    except Exception:
        logger.exception("Unexpected error while processing parse job %s", job.id)
        if fail_job(job.id, "The PDF could not be parsed due to an internal processing error."):
            _terminal_event(job.id, ParseJob.Status.FAILED)
    finally:
        try:
            file_path.unlink()
        except FileNotFoundError:
            pass


def _assert_public_https_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Webhook URLs must be public HTTPS URLs.")
    try:
        addresses = {
            ipaddress.ip_address(result[4][0])
            for result in socket.getaddrinfo(parsed.hostname, parsed.port or 443)
        }
    except OSError as exc:
        raise ValueError("Webhook hostname could not be resolved.") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("Webhook URL must resolve only to public IP addresses.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@shared_task(bind=True, max_retries=3, ignore_result=True, name="parser_api.deliver_webhook")
def deliver_webhook(self, endpoint_id, job_id, event_id, payload_json):
    attempt = self.request.retries + 1
    try:
        with transaction.atomic():
            endpoint = WebhookEndpoint.objects.get(pk=endpoint_id, is_active=True)
            if WebhookDelivery.objects.filter(
                endpoint_id=endpoint_id,
                job_id=job_id,
                success=True,
            ).exists():
                return
            delivery, created = WebhookDelivery.objects.get_or_create(
                endpoint_id=endpoint_id,
                job_id=job_id,
                attempt_count=attempt,
                defaults={
                    "locked_until": timezone.now() + WEBHOOK_DELIVERY_LEASE,
                },
            )
            if not created:
                delivery = WebhookDelivery.objects.select_for_update().get(
                    endpoint_id=endpoint_id,
                    job_id=job_id,
                    attempt_count=attempt,
                )
                if delivery.success:
                    return
                if delivery.error_details:
                    if delivery.next_attempt_at is None:
                        return
                    retry_delay = max(
                        1,
                        int((delivery.next_attempt_at - timezone.now()).total_seconds()),
                    )
                    raise self.retry(countdown=retry_delay)
                if delivery.locked_until and delivery.locked_until > timezone.now():
                    retry_delay = max(
                        1,
                        int((delivery.locked_until - timezone.now()).total_seconds()),
                    )
                    raise self.retry(countdown=retry_delay)
                delivery.locked_until = timezone.now() + WEBHOOK_DELIVERY_LEASE
                delivery.save(update_fields=["locked_until"])
            if not endpoint.is_active:
                return
    except WebhookEndpoint.DoesNotExist:
        return

    try:
        _assert_public_https_url(endpoint.url)
        body = payload_json.encode("utf-8")
        signature = hmac.new(
            endpoint.get_signing_secret().encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()
        request = urllib.request.Request(
            endpoint.url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Signature-256": f"sha256={signature}",
                "X-Event-Id": event_id,
            },
            method="POST",
        )
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(request, timeout=5) as response:
            status_code = response.status
        if not 200 <= status_code < 300:
            raise ValueError(f"Webhook returned HTTP {status_code}.")
        delivery.success = True
        delivery.response_status_code = status_code
        delivery.delivered_at = timezone.now()
        delivery.locked_until = None
        delivery.save(
            update_fields=["success", "response_status_code", "delivered_at", "locked_until"]
        )
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        delivery.error_details = str(exc)[:4000]
        delivery.response_status_code = getattr(exc, "code", None)
        delivery.locked_until = None
        logger.warning(
            "Webhook delivery %s attempt %s failed: %s",
            delivery.pk,
            attempt,
            exc,
        )
        if self.request.retries < len(WEBHOOK_RETRY_DELAYS):
            delay = WEBHOOK_RETRY_DELAYS[self.request.retries]
            delivery.next_attempt_at = timezone.now() + timedelta(seconds=delay)
            delivery.save(
                update_fields=[
                    "error_details",
                    "response_status_code",
                    "next_attempt_at",
                    "locked_until",
                ]
            )
            raise self.retry(
                exc=exc,
                countdown=delay,
            )
        delivery.save(
            update_fields=["error_details", "response_status_code", "locked_until"]
        )

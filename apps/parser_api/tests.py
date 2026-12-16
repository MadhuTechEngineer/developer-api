import json
import hashlib
import hmac
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import fitz
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from kombu.exceptions import OperationalError

from apps.accounts.models import APIKey
from apps.billing.models import Transaction, Wallet
from apps.parser_api.models import ParseJob, WebhookDelivery, WebhookEndpoint
from apps.parser_api.tasks import deliver_webhook, process_parse_job


def make_pdf(text=None):
    document = fitz.open()
    page = document.new_page(width=300, height=300)
    if text:
        page.insert_text((20, 40), text)
    result = document.tobytes()
    document.close()
    return result


def make_table_pdf():
    document = fitz.open()
    page = document.new_page(width=300, height=200)
    for x in (20, 140, 260):
        page.draw_line((x, 30), (x, 110))
    for y in (30, 70, 110):
        page.draw_line((20, y), (260, y))
    for point, text in [
        ((30, 55), "Name"),
        ((150, 55), "Amount"),
        ((30, 95), "Total"),
        ((150, 95), "42"),
    ]:
        page.insert_text(point, text)
    result = document.tobytes()
    document.close()
    return result


class ParseWorkflowTests(TestCase):
    def setUp(self):
        self.media_dir = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(MEDIA_ROOT=self.media_dir.name)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.addCleanup(self.media_dir.cleanup)

        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="api-user", password="pass")
        self.api_key, self.raw_key = APIKey.create_key(self.user, "test key")
        self.authorization = f"Bearer {self.raw_key}"

    def submit(self, text="Invoice 12 Total 13", mode="auto", output_format="JSON", config=None):
        payload = {
            "file": SimpleUploadedFile("invoice.pdf", make_pdf(text), content_type="application/pdf"),
            "mode": mode,
            "output_format": output_format,
            "parse_config": json.dumps(config or {}),
        }
        with (
            patch("apps.parser_api.api.rate_limit_exceeded", return_value=(False, 60)),
            patch(
                "apps.parser_api.api.process_parse_job.apply_async",
                return_value=SimpleNamespace(id="task-id"),
            ),
        ):
            return self.client.post(
                "/api/v1/parse",
                payload,
                HTTP_AUTHORIZATION=self.authorization,
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )

    def test_submit_authenticates_reserves_and_returns_job(self):
        response = self.submit()

        self.assertEqual(response.status_code, 202)
        job = ParseJob.objects.get(id=response.json()["job_id"])
        self.assertEqual(job.status, ParseJob.Status.PENDING)
        self.assertEqual(job.credits_reserved, 2)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 48)
        self.assertEqual(Transaction.objects.filter(transaction_type="HOLD").count(), 1)

    def test_auto_worker_settles_and_removes_source_file(self):
        response = self.submit()
        job = ParseJob.objects.get(id=response.json()["job_id"])
        source_file = Path(self.media_dir.name) / job.file_path

        process_parse_job.run(str(job.id))

        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.Status.COMPLETED)
        self.assertEqual(job.credits_charged, 1)
        self.assertEqual(job.extracted_data["pages"][0]["text"], "Invoice 12 Total 13")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 49)
        self.assertFalse(source_file.exists())
        self.assertEqual(
            Transaction.objects.filter(
                transaction_type=Transaction.TransactionType.SETTLEMENT_REFUND
            ).get().credit_amount,
            1,
        )
        with patch("apps.parser_api.api.rate_limit_exceeded", return_value=(False, 60)):
            result = self.client.get(
                f"/api/v1/parse/{job.id}/result",
                HTTP_AUTHORIZATION=self.authorization,
            )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["result"], job.extracted_data)

    def test_auto_markdown_output_has_markdown_top_level_key(self):
        response = self.submit(output_format="MARKDOWN")
        job = ParseJob.objects.get(id=response.json()["job_id"])

        process_parse_job.run(str(job.id))

        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.Status.COMPLETED)
        self.assertEqual(list(job.extracted_data), ["markdown"])
        self.assertIn("## Page 1", job.extracted_data["markdown"])

    def test_scanned_pdf_fails_and_refunds_full_hold(self):
        image_only = make_pdf()
        with (
            patch("apps.parser_api.api.rate_limit_exceeded", return_value=(False, 60)),
            patch(
                "apps.parser_api.api.process_parse_job.apply_async",
                return_value=SimpleNamespace(id="task-id"),
            ),
        ):
            response = self.client.post(
                "/api/v1/parse",
                {
                    "file": SimpleUploadedFile("scan.pdf", image_only, content_type="application/pdf"),
                    "mode": "auto",
                    "output_format": "JSON",
                    "parse_config": "{}",
                },
                HTTP_AUTHORIZATION=self.authorization,
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )
        self.assertEqual(response.status_code, 202)
        job = ParseJob.objects.get(id=response.json()["job_id"])

        process_parse_job.run(str(job.id))

        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.Status.FAILED)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 50)
        self.assertEqual(job.credits_charged, 0)
        self.assertEqual(
            Transaction.objects.filter(
                transaction_type=Transaction.TransactionType.FAILURE_REFUND
            ).get().credit_amount,
            2,
        )

    def test_rules_mode_returns_all_matches(self):
        response = self.submit(
            mode="rules",
            config={"rules": {"numbers": r"\d+"}},
        )
        job = ParseJob.objects.get(id=response.json()["job_id"])

        process_parse_job.run(str(job.id))

        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.Status.COMPLETED)
        self.assertEqual(
            job.extracted_data,
            {"extracted_rules": {"numbers": ["12", "13"]}},
        )
        self.assertEqual(job.credits_charged, 1)

    def test_idempotent_resubmission_returns_existing_job(self):
        idempotency_key = str(uuid.uuid4())
        payload = {
            "file": SimpleUploadedFile("invoice.pdf", make_pdf("Text"), content_type="application/pdf"),
            "mode": "auto",
            "output_format": "JSON",
            "parse_config": "{}",
        }
        with (
            patch("apps.parser_api.api.rate_limit_exceeded", return_value=(False, 60)),
            patch(
                "apps.parser_api.api.process_parse_job.apply_async",
                return_value=SimpleNamespace(id="task-id"),
            ) as enqueue,
        ):
            first = self.client.post(
                "/api/v1/parse",
                payload,
                HTTP_AUTHORIZATION=self.authorization,
                HTTP_IDEMPOTENCY_KEY=idempotency_key,
            )
            duplicate = self.client.post(
                "/api/v1/parse",
                {
                    "file": SimpleUploadedFile("different.pdf", make_pdf("Different"), content_type="application/pdf"),
                    "mode": "auto",
                    "output_format": "JSON",
                    "parse_config": "{}",
                },
                HTTP_AUTHORIZATION=self.authorization,
                HTTP_IDEMPOTENCY_KEY=idempotency_key,
            )

        self.assertEqual(first.status_code, 202)
        self.assertEqual(duplicate.status_code, 202)
        self.assertEqual(first.json()["job_id"], duplicate.json()["job_id"])
        self.assertEqual(enqueue.call_count, 1)
        self.assertEqual(ParseJob.objects.count(), 1)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 48)

    def test_rate_limit_has_retry_after_header(self):
        with patch(
            "apps.parser_api.api.rate_limit_exceeded",
            return_value=(True, 17),
        ):
            response = self.client.get(
                f"/api/v1/parse/{uuid.uuid4()}",
                HTTP_AUTHORIZATION=self.authorization,
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "17")

    def test_rules_and_zones_reject_markdown_before_reserving(self):
        response = self.submit(
            mode="zones",
            output_format="MARKDOWN",
            config={"zones": {"total": {"page": 1, "bbox": [0, 0, 100, 100]}}},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(ParseJob.objects.count(), 0)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 50)

    def test_auto_extracts_tables_and_charges_two_credits_for_table_pages(self):
        with (
            patch("apps.parser_api.api.rate_limit_exceeded", return_value=(False, 60)),
            patch(
                "apps.parser_api.api.process_parse_job.apply_async",
                return_value=SimpleNamespace(id="task-id"),
            ),
        ):
            response = self.client.post(
                "/api/v1/parse",
                {
                    "file": SimpleUploadedFile(
                        "table.pdf",
                        make_table_pdf(),
                        content_type="application/pdf",
                    ),
                    "mode": "auto",
                    "output_format": "JSON",
                    "parse_config": "{}",
                },
                HTTP_AUTHORIZATION=self.authorization,
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )
        self.assertEqual(response.status_code, 202)
        job = ParseJob.objects.get(id=response.json()["job_id"])

        process_parse_job.run(str(job.id))

        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.Status.COMPLETED)
        self.assertEqual(job.credits_charged, 2)
        self.assertEqual(
            job.extracted_data["pages"][0]["tables"],
            [[["Name", "Amount"], ["Total", "42"]]],
        )
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 48)

    def test_zone_mode_returns_cropped_text(self):
        response = self.submit(
            mode="zones",
            config={"zones": {"invoice": {"page": 1, "bbox": [0, 0, 200, 80]}}},
        )
        job = ParseJob.objects.get(id=response.json()["job_id"])

        process_parse_job.run(str(job.id))

        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.Status.COMPLETED)
        self.assertEqual(job.extracted_data, {"extracted_zones": {"invoice": "Invoice 12 Total 13"}})
        self.assertEqual(job.credits_charged, 1)

    def test_insufficient_credit_reservation_returns_402(self):
        Wallet.objects.filter(user=self.user).update(balance=1)

        response = self.submit()

        self.assertEqual(response.status_code, 402)
        self.assertEqual(ParseJob.objects.count(), 0)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 1)
        self.assertEqual(Transaction.objects.filter(transaction_type="HOLD").count(), 0)

    def test_invalid_pdf_is_rejected_without_reserving_credits(self):
        with patch("apps.parser_api.api.rate_limit_exceeded", return_value=(False, 60)):
            response = self.client.post(
                "/api/v1/parse",
                {
                    "file": SimpleUploadedFile(
                        "not-a-pdf.pdf",
                        b"not a PDF",
                        content_type="application/pdf",
                    ),
                    "mode": "auto",
                    "output_format": "JSON",
                    "parse_config": "{}",
                },
                HTTP_AUTHORIZATION=self.authorization,
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(ParseJob.objects.count(), 0)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 50)

    def test_queue_failure_marks_job_failed_and_refunds_hold(self):
        payload = {
            "file": SimpleUploadedFile(
                "invoice.pdf",
                make_pdf("Text"),
                content_type="application/pdf",
            ),
            "mode": "auto",
            "output_format": "JSON",
            "parse_config": "{}",
        }
        with self.assertLogs("apps.parser_api.api", level="ERROR"):
            with (
                patch("apps.parser_api.api.rate_limit_exceeded", return_value=(False, 60)),
                patch(
                    "apps.parser_api.api.process_parse_job.apply_async",
                    side_effect=OperationalError("broker unavailable"),
                ),
            ):
                response = self.client.post(
                    "/api/v1/parse",
                    payload,
                    HTTP_AUTHORIZATION=self.authorization,
                    HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                )

        self.assertEqual(response.status_code, 503)
        job = ParseJob.objects.get()
        self.assertEqual(job.status, ParseJob.Status.FAILED)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 50)
        self.assertEqual(
            Transaction.objects.filter(
                transaction_type=Transaction.TransactionType.FAILURE_REFUND
            ).get().credit_amount,
            2,
        )

    def test_webhook_signs_raw_payload_and_logs_success(self):
        endpoint, raw_secret = WebhookEndpoint.create_with_secret(
            self.user,
            "https://example.com/webhook",
        )
        job = ParseJob.objects.create(
            user=self.user,
            api_key=self.api_key,
            idempotency_key=uuid.uuid4(),
            file_name="invoice.pdf",
            file_path="uploads/test.pdf",
            page_count=1,
        )
        payload = json.dumps({"job_id": str(job.id), "status": "COMPLETED"})
        response = MagicMock()
        response.status = 204
        response.__enter__.return_value = response
        opener = MagicMock()
        opener.open.return_value = response

        with (
            patch("apps.parser_api.tasks._assert_public_https_url"),
            patch("apps.parser_api.tasks.urllib.request.build_opener", return_value=opener),
        ):
            deliver_webhook.run(
                str(endpoint.id),
                str(job.id),
                "event-123",
                payload,
            )
            deliver_webhook.run(
                str(endpoint.id),
                str(job.id),
                "event-123",
                payload,
            )

        delivery = WebhookDelivery.objects.get(endpoint=endpoint, job=job)
        self.assertTrue(delivery.success)
        self.assertEqual(delivery.response_status_code, 204)
        self.assertEqual(opener.open.call_count, 1)
        self.assertEqual(endpoint.get_signing_secret(), raw_secret)
        sent_request = opener.open.call_args.args[0]
        expected_signature = hmac.new(
            raw_secret.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        self.assertEqual(
            sent_request.get_header("X-signature-256"),
            f"sha256={expected_signature}",
        )
        self.assertEqual(sent_request.get_header("X-event-id"), "event-123")

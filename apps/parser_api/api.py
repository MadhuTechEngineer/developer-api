import json
import logging
import uuid
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from kombu.exceptions import OperationalError
from ninja import File, Form, NinjaAPI, UploadedFile
from ninja.errors import HttpError
from redis.exceptions import RedisError

from apps.billing.services import InsufficientCredits, fail_job, reserve_job_credits
from apps.parser_api.auth import APIKeyAuth, rate_limit_exceeded
from apps.parser_api.models import ParseJob
from apps.parser_api.tasks import process_parse_job
from apps.parser_api.validation import ParseRequestError, inspect_pdf

logger = logging.getLogger(__name__)


class RateLimitError(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after


api = NinjaAPI(
    title="PDF Parser Developer API",
    version="1.0.0",
    description="Usage-metered async PDF extraction API supporting Auto, Rules, and Zones modes.",
)


@api.exception_handler(RateLimitError)
def handle_rate_limit(request, exc):
    response = HttpResponse(
        json.dumps({"detail": "Rate limit exceeded."}),
        status=429,
        content_type="application/json",
    )
    response["Retry-After"] = str(exc.retry_after)
    return response


def enforce_rate_limit(request):
    try:
        exceeded, retry_after = rate_limit_exceeded(request.auth)
    except (RedisError, OSError, ValueError) as exc:
        logger.exception("Redis rate limiting failed for API key %s", request.auth.pk)
        raise HttpError(503, "Rate limiting is temporarily unavailable.") from exc
    if exceeded:
        raise RateLimitError(retry_after)


def _job_response(job):
    response = {
        "job_id": str(job.id),
        "status": job.status,
        "created_at": job.created_at.isoformat(),
        "page_count": job.page_count,
        "credits_reserved": job.credits_reserved,
        "credits_charged": job.credits_charged,
    }
    if job.status == ParseJob.Status.COMPLETED:
        response["result"] = job.extracted_data
    elif job.status == ParseJob.Status.FAILED:
        response["error"] = job.error_message
    return response


@api.get("/health", tags=["System"])
def health_check(request):
    return {"status": "ok"}


@api.post("/parse", auth=APIKeyAuth(), tags=["Parsing"])
def submit_parse(
    request,
    file: UploadedFile = File(...),
    mode: str = Form("auto"),
    output_format: str = Form("JSON"),
    parse_config: str = Form("{}"),
):
    enforce_rate_limit(request)
    idempotency_header = request.headers.get("Idempotency-Key", "")
    try:
        idempotency_key = uuid.UUID(idempotency_header)
    except (ValueError, AttributeError) as exc:
        raise HttpError(400, "A valid UUID Idempotency-Key header is required.") from exc

    existing_job = ParseJob.objects.filter(
        user=request.auth.user,
        idempotency_key=idempotency_key,
    ).first()
    if existing_job is not None:
        return api.create_response(request, _job_response(existing_job), status=202)

    if file.size > settings.MAX_PDF_UPLOAD_SIZE:
        raise HttpError(413, "PDF uploads may not exceed 25 MB.")
    try:
        parse_config_data = json.loads(parse_config)
    except json.JSONDecodeError as exc:
        raise HttpError(400, "parse_config must contain valid JSON.") from exc
    file_bytes = file.read()
    try:
        page_count = inspect_pdf(file_bytes, mode, output_format, parse_config_data)
    except ParseRequestError as exc:
        raise HttpError(exc.status, exc.message) from exc

    job_id = uuid.uuid4()
    file_name = file.name.replace("\\", "/").rsplit("/", 1)[-1][:255]
    relative_file_path = f"uploads/{job_id}.pdf"
    absolute_file_path = Path(settings.MEDIA_ROOT) / relative_file_path
    absolute_file_path.parent.mkdir(parents=True, exist_ok=True)
    absolute_file_path.write_bytes(file_bytes)
    hold_amount = page_count * 2
    try:
        with transaction.atomic():
            reserve_job_credits(request.auth.user, job_id, hold_amount)
            job = ParseJob.objects.create(
                id=job_id,
                user=request.auth.user,
                api_key=request.auth,
                idempotency_key=idempotency_key,
                file_name=file_name,
                file_path=relative_file_path,
                page_count=page_count,
                mode=mode,
                output_format=output_format,
                parse_config=parse_config_data,
                credits_reserved=hold_amount,
            )
    except InsufficientCredits as exc:
        absolute_file_path.unlink(missing_ok=True)
        raise HttpError(402, "Insufficient credits for the required reservation.") from exc
    except IntegrityError as exc:
        absolute_file_path.unlink(missing_ok=True)
        job = ParseJob.objects.filter(
            user=request.auth.user,
            idempotency_key=idempotency_key,
        ).first()
        if job is not None:
            return api.create_response(request, _job_response(job), status=202)
        raise HttpError(409, "A parse job with this idempotency key already exists.") from exc

    try:
        task = process_parse_job.apply_async(args=[str(job.id)])
    except (OperationalError, RedisError, OSError, TimeoutError) as exc:
        logger.exception("Could not enqueue parse job %s", job.id)
        fail_job(job.id, "The parsing worker could not be reached. Please retry.")
        absolute_file_path.unlink(missing_ok=True)
        raise HttpError(503, "The parsing service is temporarily unavailable.") from exc

    ParseJob.objects.filter(pk=job.pk).update(celery_task_id=task.id)
    return api.create_response(request, _job_response(job), status=202)


@api.get("/parse/{job_id}", auth=APIKeyAuth(), tags=["Parsing"])
def get_parse_job(request, job_id: uuid.UUID):
    enforce_rate_limit(request)
    job = ParseJob.objects.filter(id=job_id, user=request.auth.user).first()
    if job is None:
        raise HttpError(404, "Parse job not found.")
    return _job_response(job)


@api.get("/parse/{job_id}/result", auth=APIKeyAuth(), tags=["Parsing"])
def get_parse_result(request, job_id: uuid.UUID):
    enforce_rate_limit(request)
    job = ParseJob.objects.filter(id=job_id, user=request.auth.user).first()
    if job is None:
        raise HttpError(404, "Parse job not found.")
    if job.status == ParseJob.Status.FAILED:
        raise HttpError(409, job.error_message or "Parse job failed.")
    if job.status != ParseJob.Status.COMPLETED:
        raise HttpError(409, "Parse job is not complete.")
    return {
        "job_id": str(job.id),
        "status": job.status,
        "result": job.extracted_data,
        "credits_charged": job.credits_charged,
    }

# PDF Parser Developer API

## Local setup

1. Copy `.env.example` to `.env` and set the Django secret, database credentials, and a generated Fernet key. Generate the encryption key with:

   ```powershell
   .\venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

2. Start PostgreSQL and Redis, then run migrations:

   ```powershell
   .\venv\Scripts\python.exe manage.py migrate
   ```

3. Start the Django API and a Celery worker in separate terminals:

   ```powershell
   .\venv\Scripts\python.exe manage.py runserver
   .\venv\Scripts\celery.exe -A config worker --loglevel=info --pool=solo
   ```

   `--pool=solo` is for local Windows development. Use Celery's prefork pool in a Linux deployment.

4. Create an account and API key. API keys can be created through Django admin or printed once with:

   ```powershell
   .\venv\Scripts\python.exe manage.py create_api_key <username> --name "local development"
   ```

   The command prints the raw key once. Only its SHA-256 hash is stored.

Run the workflow tests with:

```powershell
.\venv\Scripts\python.exe manage.py test apps.parser_api --settings=config.test_settings
```

The test settings use an isolated in-memory SQLite database. Production and normal development use PostgreSQL from `.env`.

## Submit a parse job

`POST /api/v1/parse` accepts multipart form data. Supply a UUID `Idempotency-Key` header and an API key in `Authorization`.

```text
Authorization: Bearer sk_live_<token>
Idempotency-Key: 8ebf5328-f493-4fb9-86c7-ed266c9d22a1
```

Form fields:

- `file`: PDF, maximum 25 MB and 50 pages.
- `mode`: `auto` (default), `rules`, or `zones`.
- `output_format`: `JSON` (default) or `MARKDOWN`; rules/zones require JSON.
- `parse_config`: JSON string; required for rules/zones.

The API validates the PDF, reserves up to two credits per page, queues a Celery job, and responds with HTTP 202 and a `job_id`. Poll `GET /api/v1/parse/{job_id}` for status and result. `GET /api/v1/parse/{job_id}/result` returns the result once complete.

Auto mode extracts each page's selectable text and structured tables separately. A page with a table costs two credits; a text-only page costs one. Rules and zones cost one credit per page. Scanned/image-only pages fail and refund the full reservation.

Example `parse_config` values:

```json
{"rules": {"invoice_numbers": "Invoice\\s+(\\w+)"}}
```

```json
{"zones": {"total": {"page": 1, "bbox": [20, 40, 260, 100]}}}
```

Zone page numbers are 1-based and bounding boxes use PyMuPDF page points, with the origin at the top-left.

Webhook endpoints can be created in Django admin. The signing secret is shown once at creation; requests use `X-Signature-256` and `X-Event-Id`. Delivery attempts and retry scheduling are recorded in the admin.

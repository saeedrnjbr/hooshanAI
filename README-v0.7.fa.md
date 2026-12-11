# Riton Document RAG v0.7.0 - Automatic indexing queue

این نسخه DOCX، PDF متنی و XLSX و سرویس‌های مکالمه/جستجو را از نسخهٔ قبل حفظ می‌کند و موارد زیر را اضافه می‌کند:

- ستون `documents.rag_status` با پیش‌فرض دیتابیس `pending` (و مقادیر `processing`, `ready`, `failed`).
- آدرس پایهٔ `FILE_BASE_URL` برای فایل‌هایی که `file_path` آن‌ها تنها مسیر نسبی مانند `policies/sample.pdf` است. URL کامل قدیمی برای سازگاری پذیرفته می‌شود.
- Worker مستقل دائمی با poll روی PostgreSQL؛ بعد از دانلود، chunk و embedding موفق، سند `ready` می‌شود.
- انتخاب اتمیک job با `SELECT ... FOR UPDATE SKIP LOCKED`؛ تلاش مجدد با backoff، ثبت خطای امن، و بازیابی jobهای رهاشده بعد از lease.
- `GET /documents/{id}/rag-status` و `POST /documents/{id}/rag-retry`.
- اسکریپت نصب `launchd` روی macOS برای اجرا هنگام ورود به سیستم و راه‌اندازی مجدد پس از توقف.

## نصب روی مک (بدون Docker)

ابتدا PostgreSQL و افزونهٔ `pgvector` باید از قبل نصب و قابل اتصال باشند. در پوشهٔ پروژه:

```bash
uv sync --python 3.12 --extra dev
cp .env.example .env
```

فایل `.env` را تنظیم کنید (کلیدهای واقعی را در Git ذخیره نکنید):

```dotenv
DATABASE_URL=postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/DB_NAME
AUTO_INIT_DB=true
API_KEY=your-private-local-api-key
AI_API_KEY=your-arvan-key
AI_BASE_URL=https://api.arvancloudai.ir/v1
AI_EMBEDDING_MODEL=Embedding-3-Large
AI_CHAT_MODEL=Gemini-3.1-Flash-Lite-Preview
FILE_BASE_URL=https://files.example.com/uploads/
RAG_POLL_INTERVAL_SECONDS=10
RAG_WORKER_LEASE_SECONDS=3600
RAG_MAX_ATTEMPTS=5
RAG_RETRY_BASE_SECONDS=30
PDF_OCR_ENABLED=false
```

**نمونهٔ جدول `documents`:**

```sql
INSERT INTO documents (file_name, file_path)
VALUES ('sample.pdf', 'policies/2026/sample.pdf')
RETURNING id, rag_status;
```

URL نهایی: `https://files.example.com/uploads/policies/2026/sample.pdf`.
مسیرها باید نسبی باشند، بدون `/` ابتدایی، `..` یا query. برای مهاجرت تدریجی، URL مطلق HTTP/HTTPS قبلی نیز پذیرفته می‌شود.

### اجرای API

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

`AUTO_INIT_DB=true` جدول موجود `documents` را حفظ و migration `0005_rag_queue` را هنگام راه‌اندازی اجرا می‌کند. اگر مقدار `false` است:

```bash
uv run alembic upgrade head
```

**مهم:** بالا آمدن API به تنهایی Worker را اجرا نمی‌کند. Worker یک فرایند مستقل است تا با `uvicorn --reload` یا چند پردازش وب، job چندبار اجرا نشود.

### یک بار اجرای Worker در foreground برای تست

```bash
uv run python -m app.worker --once
```

`--once` حداکثر یک سند آماده را پردازش می‌کند. `--drain` همهٔ سندهای آمادهٔ آن لحظه را پردازش می‌کند. برای poll دائمی:

```bash
uv run python -m app.worker
```

### اجرای خودکار دائمی روی macOS با launchd

پس از نصب `uv sync` و آماده‌شدن `.env`، یک بار اجرا کنید:

```bash
uv run python scripts/install_launchd.py
```

این دستور یک LaunchAgent در `~/Library/LaunchAgents/com.riton.rag-worker.plist` می‌سازد. اجرای مجدد/ورود مجدد کاربر Worker را فعال می‌کند. خروجی در `~/Library/Logs/Riton/` ثبت می‌شود. چون عامل از `.venv/bin/python` استفاده می‌کند، با فعال‌سازی دستی virtualenv کاری ندارید.

بررسی وضعیت:

```bash
launchctl print gui/$(id -u)/com.riton.rag-worker
```

توقف و حذف عامل:

```bash
launchctl bootout gui/$(id -u)/com.riton.rag-worker
rm ~/Library/LaunchAgents/com.riton.rag-worker.plist
```

این LaunchAgent در نشست کاربر مک کار می‌کند. برای سرویس system-wide / boot بدون login باید سرویس‌منیجر سرور یا LaunchDaemon جداگانه تنظیم شود.

## وضعیت و تکرار خودکار

هر سند با `pending` شروع می‌کند. Worker آن را `processing` می‌کند و `rag_attempts` را افزایش می‌دهد. بعد از ساخت موفق **تمام** embeddingهای چانک‌های فرزند، `ready` ثبت می‌شود؛ اگر دانلود، parse یا API آروان خطا بدهد، `failed` و زمان تلاش بعدی ثبت می‌شوند. پس از حداکثر تلاش تنظیم‌شده، برای تکرار باید سند را دستی `pending` کرد.

```bash
curl -H 'X-API-Key: your-private-local-api-key' \
 http://127.0.0.1:8000/documents/123/rag-status
```

برای دوباره‌دادن سند شکست‌خورده به صف:

```bash
curl -X POST -H 'X-API-Key: your-private-local-api-key' \
 http://127.0.0.1:8000/documents/123/rag-retry
```

اگر فایل یا مسیر آن پس از آماده‌شدن تغییر کرد، برای re-index مقدار `rag_status` را به `pending` برگردانید یا مسیر `/rag-retry` را فراخوانی کنید. تغییر مستقیم ستون `file_path` در دیتابیس بدون requeue، خودبه‌خود status را ریست نمی‌کند.

`/documents/{id}/index` دستی همچنان کار می‌کند و بعد از موفقیت embedding، خودکار `ready` می‌شود؛ `/documents/{id}/chunk` در صورت تغییر محتوا، وضعیت را `pending` می‌کند. Worker، API آروان و PostgreSQL همه باید در دسترس باشند.

## تست و محدودیت‌ها

```bash
uv run pytest -q
```

برای تست اتصال به PostgreSQL از `TEST_DATABASE_URL` و تست‌های `-m integration` استفاده کنید. در محیط ساخت حاضر، دانلود همهٔ وابستگی‌ها ممکن نبود؛ فقط تست‌های دانلود و resolve URL قابل اجرا بودند. برای اطمینان کامل، ابتدا migration و فرایند `--once` را در یک دیتابیس تستی اجرا کنید.

Worker برای پردازش‌های طولانی از lease استفاده می‌کند؛ در صورت طولانی‌ترشدن پردازش از `RAG_WORKER_LEASE_SECONDS` ممکن است کار دوم پس از پایان lease برداشته شود. این مقدار را با حداکثر زمان مورد انتظار تنظیم کنید. قفل رکورد هنگام parse و embed، و سازوکار idempotent ذخیره‌سازی، احتمال اجرای تکراری را کاهش می‌دهند؛ اما exactly-once بودن فراخوانی خارجی تضمین نمی‌شود.

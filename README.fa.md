**آخرین تغییر: [تولید آزمون غیرهم‌زمان و Worker — v0.11.17](README-v0.11.17.fa.md)**

# Riton v0.11.14

برای نمایش نام فایل به جای [S1]، README-v0.11.14.fa.md را ببینید.

# نسخهٔ 0.11.13 — اصلاح شناسهٔ اسناد مکالمات

برای تغییرات و دستور PATCH به `README-v0.11.13.fa.md` مراجعه کنید.

> **نسخهٔ 0.11.7:** ستون منبع `document_versions.storage_path` به جای `sha256` استفاده می‌شود. ساخت URL با `FILE_BASE_URL + storage_path` انجام می‌شود. تغییر نام ستون اصلی فقط توسط مالک دیتابیس انجام می‌شود؛ Riton آن را ALTER نمی‌کند. راهنما: `README-v0.11.7.fa.md`.

> **تغییر نسخهٔ 0.11.6:** کلید اصلی `document_versions.id` از نوع UUID است، `rag_status` رشتهٔ آزاد با مقدار اولیهٔ خالی است و تمام Foreign Keyهای RAG با UUID تعریف می‌شوند. `documents` استفاده نمی‌شود. جدول اصلی با Migration تغییر نمی‌کند. جزئیات در `README-v0.11.6.fa.md`.

> نسخهٔ 0.11.5: فعال‌سازی خودکار pgvector با `CREATE EXTENSION IF NOT EXISTS vector`؛ جزئیات در `README-v0.11.5.fa.md`.
> نسخهٔ 0.11.4: تنها جدول منبع خارجی `document_versions` است؛ جدول `documents` نیاز نیست. جزئیات: `README-v0.11.4.fa.md`.

> **نسخه 0.11.3:** قبل از هر اجرا [راهنمای دیتابیس غیرمخرب](README-v0.11.3.fa.md) را بخوانید.

**تغییر مهم v0.11.2:** ستون `sha256` فقط نام فایل است و بررسی هش ندارد. برای جزئیات `README-v0.11.2.fa.md` را ببینید.

# Riton Document RAG v0.11.2 — document_versions

این نسخه بر پایهٔ v0.10.0 است و Streaming + Hybrid Retrieval + اصلاح ZIP را حفظ می‌کند.

## تغییر قرارداد دیتابیس

منبع تمام عملیات ایندکس و Worker اکنون `document_versions` است، نه `documents`.

- کلید اصلی: `document_versions.id` (BIGINT)
- نام فایل روی فضای ذخیره‌سازی: `document_versions.sha256` (رشتهٔ آزاد)
- وضعیت صف: `rag_status` به‌همراه `rag_attempts`، `rag_error`، `rag_updated_at`، `rag_next_attempt_at`، `rag_lease_until`
- `file_name` و `file_path` دیگر در مدل منبع لازم نیستند.
- جداول وابسته همان نام `document_id` را نگه می‌دارند، ولی FK آن به **`document_versions.id`** اشاره می‌کند. در API هم `/documents/{document_id}` به **شناسهٔ نسخه** اشاره می‌کند تا کلاینت‌های فعلی نشکنند.
- ستون `file_name` در خروجی‌های جستجو برای سازگاری حفظ شده ولی مقدار آن `sha256` است، نه نام اصلی فایل.

## نحوهٔ دانلود با FILE_BASE_URL

مقدار `document_versions.sha256` **نام فایل در فضای ذخیره‌سازی** است. از همان تنظیم قبلی استفاده کن:

```dotenv
FILE_BASE_URL=https://files.example.com/uploads/
```

برای مثال اگر `sha256` برابر `abcdef...` باشد، فایل از `https://files.example.com/uploads/abcdef...` دانلود می‌شود. هیچ متغیر `SOURCE_SHA256_URL_TEMPLATE` وجود ندارد و نیازی به پسوند اضافه نیست.

در این نسخه چون ستون نام یا نوع فایل نداریم، فرمت PDF/DOCX/XLSX/ZIP از محتوای فایل شناسایی می‌شود؛ سورس منفردِ بدون پسوند به‌شکل متن عمومی ایندکس می‌شود و AST آن قابل تضمین نیست.

**هیچ تطبیق هش با مقدار ستون انجام نمی‌شود.** این فیلد صرفاً نام فایل است؛ هش واقعی محتوای دانلودشده فقط برای تشخیص تغییر محتوا در متادیتای Chunk محاسبه می‌شود.

## Migration (بدون حذف داده)

**قبل از ارتقا از PostgreSQL بکاپ بگیر. Worker و API قدیمی را متوقف کن.**

```bash
uv sync --python 3.12 --extra dev --extra code
uv run alembic upgrade head
```

Migration `0007_document_versions`، جدول را در صورت نبود ایجاد می‌کند، ستون‌های وضعیت را در صورت لزوم اضافه می‌کند و FKهای جدول‌های RAG را منتقل می‌کند. اگر `document_id`های فعلی در `document_versions` وجود نداشته باشند یا هش Chunkهای قبلی با نسخه ناسازگار باشد، Migration متوقف می‌شود. **خودکار و حدسی داده‌ها را منتقل نمی‌کند.** جدول `documents` تاریخی برای ایمنی حذف نمی‌شود، اما Riton دیگر از آن نمی‌خواند.

برای داده‌های تازه نمونه:

```sql
INSERT INTO document_versions (id, sha256, rag_status)
VALUES (101, 'hoozhan.zip', 'pending');
```

مقدار ستون صرفاً نام فایل روی فضای ذخیره‌سازی است. ممکن است جدول واقعی `document_versions` شما ستون‌های اجباری دیگری داشته باشد که باید طبق schema خودتان پر شوند.

Worker:

```bash
uv run python -m app.worker --once
```

API:

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Runflare

فایل‌های `requirements.txt`، `.python-version` و ورودی `main.py` در ریشه قرار گرفته‌اند. Gunicorn برای FastAPI باید با ASGI worker اجرا شود؛ دستور پیشنهادی:

```bash
gunicorn app.main:app -k uvicorn.workers.UvicornWorker -w 1 -b 0.0.0.0:8000
```

تنظیمات DATABASE_URL، AI_API_KEY، API_KEY و FILE_BASE_URL را در متغیرهای محیطی تنظیم کن.

**پوشش آزمون:** فقط بررسی نحوی و تست‌های قابل اجرای محیط ساخت؛ آزمون یکپارچهٔ PostgreSQL/Runflare/Arvan انجام نشده و این نسخه هنوز Production-certified نیست.

برای اطلاعات فنی قبلی به `README-v0.10.fa.md` و `README-v0.9.fa.md` مراجعه کن.

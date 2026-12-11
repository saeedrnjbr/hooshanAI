# Riton RAG 0.11.3 — اتصال غیرمخرب به دیتابیس برنامه

`documents` و `document_versions` متعلق به برنامه اصلی هستند. Riton نه آنها را می‌سازد و نه ساختارشان را تغییر می‌دهد یا حذف می‌کند.

- قبل از فعال شدن API، وجود هر دو جدول و ستون‌های مورد نیاز `document_versions` کنترل می‌شود.
- ستون `sha256` نام فایل متنی است و زیر `FILE_BASE_URL` قرار می‌گیرد؛ بررسی هش ندارد.
- تنها جدول‌های مستقل RAG ساخته می‌شوند: `document_chunking_state`, `document_chunks`, `document_chunk_embeddings`, `excel_sheets`, `excel_rows`, `excel_relations`, `code_files`, `code_symbols`, `code_dependencies`, `conversations`, `conversation_messages`.
- جدول نسخه‌بندی Migration این برنامه `riton_rag_alembic_version` است؛ جدول `alembic_version` برنامه اصلی دست‌نخورده می‌ماند.
- نصب افزونه `vector` باید قبلاً توسط مدیر دیتابیس انجام شده باشد.
- اگر جدول‌های RAG از نسخه‌های قبلی وجود داشته باشند اما FK به `documents` داشته باشند، تغییر خودکار انجام نمی‌شود و با خطای واضح متوقف می‌شود.
- Downgrade به صورت عمدی ممنوع است تا جدول یا داده‌ای پاک نشود.
- **پیش‌شرط مهم:** جدول `document_versions` باید شامل `id`, `sha256`, `rag_status`, `rag_attempts`, `rag_error`, `rag_updated_at`, `rag_next_attempt_at`, `rag_lease_until` باشد؛ این ستون‌ها در این بسته اضافه نمی‌شوند.

## نصب

قبل از اجرا از دیتابیس بکاپ بگیرید. ابتدا روی دیتابیس آزمایشی که کپی ساختار اصلی را دارد اجرا کنید.

```bash
uv sync --python 3.12 --extra code
uv run alembic upgrade head
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

برای Runflare دستور اجرای FastAPI با پورت 8000 و متغیرهای `DATABASE_URL` و `FILE_BASE_URL` لازم است. Worker نیز باید جدا اجرا شود.

**توجه:** این مهاجرت عمداً از مجموعه migrationهای قدیمی مستقل است. اگر جدول‌های RAG قبلاً ساخته شده‌اند، به جای پاک‌کردن آن‌ها، ساختار و FKها بررسی می‌شود.

## دربارهٔ نصب قدیمی

در نسخه‌های قبلی Riton یک فایل `scripts/bootstrap_documents.sql` برای ساخت جدول نمونهٔ `documents` وجود داشت؛ این فایل در نسخهٔ حاضر حذف شده است. اجرای آن برای دیتابیس تو مجاز نیست.

بستهٔ جدید از دفترچهٔ جداگانهٔ `riton_rag_alembic_version` استفاده می‌کند و به `alembic_version` سیستم اصلی دست نمی‌زند. اگر RAG از نسخهٔ قبلی جدول‌هایی ساخته که به `documents` FK دارند، برای تبدیل به `document_versions` نیاز به Migration اختصاصی و بازبینی داده‌های موجود است؛ این نسخه عمداً چنین تغییر خطرناکی را به صورت خودکار انجام نمی‌دهد.

اگر دسترسی کاربر PostgreSQL را مدیریت می‌کنی، می‌توانی ایجاد/حذف/تغییر ساختار دو جدول اصلی را با مجوزهای دیتابیس هم ممنوع کنی؛ اجرای مهاجرت Riton را با کاربری انجام بده که فقط روی جدول‌ها و schema مربوط به RAG دسترسی ایجاد دارد.

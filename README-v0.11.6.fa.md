# Riton v0.11.6 - UUID external document_versions

- `document_versions.id` از نوع UUID و `rag_status` از نوع رشتهٔ TEXT با مقدار اولیهٔ خالی در مدل SQLModel است. این جدول متعلق به سیستم میزبان است و Riton آن را ایجاد یا تغییر نمی‌دهد.
- همهٔ کلیدهای `document_id` در جداول RAG نوع UUID دارند و ورودی/خروجی APIهای RAG نیز UUID است.
- `sha256` همچنان صرفاً نام فایل رشته‌ای است و دانلود از `FILE_BASE_URL + sha256` انجام می‌شود.
- Worker علاوه بر `pending` مقدار خالی `rag_status` را به عنوان آمادهٔ پردازش می‌شناسد. در حین پردازش مقادیر `processing`، `ready` و `failed` نوشته می‌شوند.
- اگر جداول RAG از قبل ستون document_id عددی دارند، migration به جای تغییر خودکار یا پاک‌کردن داده‌ها متوقف می‌شود؛ باید انتقال دادهٔ جداگانه و کنترل‌شده انجام شود.
- فایل requirements.txt را برای Runflare با `uv export --no-hashes --no-dev --extra code --no-emit-project -o requirements.txt` از Python 3.12 ایجاد کنید.
- تست end-to-end روی PostgreSQL خارجی و Runflare در محیط ساخت اجرا نشده است.

روی Runflare نسخه Python را 3.12 قرار دهید. ریشه پروژه فایل `main.py` و `requirements.txt` دارد. راه‌اندازی با `uvicorn app.main:app --host 0.0.0.0 --port 8000 --loop asyncio` انجام شود.

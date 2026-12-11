# Riton v0.11.4 — فقط document_versions

- تنها جدول متعلق به برنامهٔ میزبان که Riton نیاز دارد `document_versions` است.
- وجود جدول `documents` بررسی نمی‌شود و هیچ مدل یا Foreign Key فعالی به آن وابسته نیست.
- Riton هیچ‌گونه CREATE/ALTER/DROP روی `document_versions` انجام نمی‌دهد.
- جداول اختصاصی RAG در همان دیتابیس، کنار `document_versions` ساخته می‌شوند.
- جدول ثبت Migration اختصاصی `riton_rag_alembic_version` است.
- `sha256` نام فایل معمولی زیر `FILE_BASE_URL` است و الزاماً هش نیست.
- ستون‌های لازم در `document_versions`: `id`, `sha256`, `rag_status`, `rag_attempts`, `rag_error`, `rag_updated_at`, `rag_next_attempt_at`, `rag_lease_until`. نبود هر یک از این فیلدها باعث توقف با خطای مشخص می‌شود؛ Riton آن‌ها را اضافه نمی‌کند.

## راه‌اندازی

```bash
uv sync --python 3.12 --extra code
uv run alembic upgrade head
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**مهم:** قبل از اجرای Migration روی دیتابیس اصلی بکاپ بگیرید. تست واقعی PostgreSQL/Arvan در محیط ساخت انجام نشده است. اگر جداول قدیمی RAG به `documents` کلید خارجی داشته باشند، برنامه عمداً بدون دست‌کاری آن‌ها متوقف می‌شود و انتقال آن داده‌ها نیازمند Migration جداگانه است.

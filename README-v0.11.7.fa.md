# Riton RAG v0.11.7 — rename external source field to storage_path

- تنها جدول منبع RAG، `document_versions` است. این جدول متعلق به برنامه میزبان است و **Riton هیچ `CREATE`، `DROP` یا `ALTER` روی آن اجرا نمی‌کند**.
- فیلد نام/مسیر نسبی فایل از `sha256` به `storage_path` تغییر کرده و نوع آن `TEXT` است؛ هیچ بررسی هش SHA-256 روی آن انجام نمی‌شود.
- `document_versions.id` همچنان `UUID` و `rag_status` همچنان رشتهٔ آزاد `TEXT` با پیش‌فرض `''` است.
- آدرس دانلود: `FILE_BASE_URL` + مقدار `storage_path`، با کنترل مسیر نسبی و جلوگیری از traversal.
- جدول اختصاصی RAG به نام `document_chunking_state` همچنان `source_sha256` را برای **هش واقعی محتوای دانلودشده** حفظ می‌کند. این ستون مربوط به جدول منبع نیست و نباید تغییر نام داده شود.
- API و Worker همچنان از شناسه‌های UUID استفاده می‌کنند. Streaming و Hybrid Code Retrieval حفظ شده‌اند.

## اگر جدول اصلی هنوز ستون قدیمی دارد

**تنها توسط مالک دیتابیس و پس از بکاپ:**

```sql
ALTER TABLE public.document_versions RENAME COLUMN sha256 TO storage_path;
```

این دستور داده‌های موجود را حفظ می‌کند؛ ولی برنامه‌های دیگری که هنوز از نام قدیمی استفاده می‌کنند باید همزمان به‌روزرسانی شوند. اگر ستون از قبل `storage_path` نام دارد، دستور را **اجرا نکن**. Riton خودش این دستور را اجرا نمی‌کند.

برای بررسی:

```sql
SELECT column_name, data_type
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'document_versions'
  AND column_name IN ('sha256', 'storage_path');
```

نمونه داده برای فایل موجود:

```sql
INSERT INTO public.document_versions (storage_path)
VALUES ('hoozhan.zip');
```

## Runflare

Python 3.12 را در Build/Runtime انتخاب کن و `requirements.txt` موجود را Deploy کن. اجرای API:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --loop asyncio
```

اجرای دستی Worker:

```bash
cd /app && python -m app.worker --once
```

این بسته روی دیتابیس خارجی و Runflare به صورت end-to-end آزمایش نشده است؛ ابتدا روی محیط تست اجرا شود.

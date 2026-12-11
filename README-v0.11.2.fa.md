# Riton RAG v0.11.2 — sha256 یک نام فایل معمولی است

در جدول `document_versions` ستون `sha256` فقط نام یا مسیر نسبی فایل روی سرور است؛ به معنی هش محتوای فایل نیست. پسوند، طول و ترکیب حروف آن محدود به فرمت هش نیست.

آدرس دانلود با `FILE_BASE_URL` ساخته می‌شود:

```dotenv
FILE_BASE_URL=https://files.example.com/uploads/
```

مثال `sha256=hoozhan.zip` → `https://files.example.com/uploads/hoozhan.zip`.

- اعتبارسنجی ۶۴ کاراکتر هگز و خطاهای `invalid_sha256` و `sha256_mismatch` حذف شدند.
- بررسی‌های امنیتی مسیر نسبی (جلوگیری از `../`، URL خارجی و ورودی خالی) باقی مانده‌اند.
- هش واقعی *محتوای دانلودشده* فقط داخل `document_chunking_state.source_sha256` برای تشخیص تغییر محتوا ذخیره می‌شود؛ مستقل از نام فایل.
- Migration جدید `0008_opaque_source_filename` نوع `document_versions.sha256` را به TEXT تبدیل می‌کند.
- Streaming، Hybrid Search، پردازش ZIP و سایر قابلیت‌های نسخه قبلی حفظ شده‌اند.

```bash
uv run alembic upgrade head
uv run python -m app.worker --once
```

اگر نسخهٔ قبلی Worker در حال اجراست، آن را متوقف و نسخهٔ جدید را اجرا کن. برای سندی که `failed` شده، پس از بروزرسانی کد و Migration، از API `rag-retry` یا با رعایت وضعیت واقعی Worker آن را به `pending` برگردان.

توجه: Migration `0007` تاریخی برای پایگاه‌های از قبل ارتقایافته دست‌نخورده باقی مانده است. اگر تازه در حال مهاجرت داده‌های Chunk از ساختار قدیمی هستی، قید سازگاری آن Migration ممکن است به نگاشت دستی نیاز داشته باشد.

# گزارش بررسی v0.11.2

- قرارداد فیلد `document_versions.sha256`: نام فایل (string)، بدون اعتبارسنجی فرمت هش.
- حذف بررسی انطباق نام فایل با SHA-256 محتوای دانلودشده.
- URL از `FILE_BASE_URL` و رشتهٔ filename ساخته می‌شود؛ URL مطلق و مسیرهای ناامن رد می‌شوند.
- متادیتای `document_chunking_state.source_sha256` همچنان یک digest واقعی از *محتوای دانلودشده* برای تشخیص تغییرات است، نه مقدار نام فایل.
- مدل SQLModel برای فیلد `sha256` از TEXT استفاده می‌کند و Migration `0008_opaque_source_filename` محدودیت VARCHAR(64) را حذف می‌کند.
- تغییر نسخهٔ Pipeline به v6 برای بازپردازش صحیح رکوردهای قدیمی.
- تست‌های مستقل: 114 تست موفق (source/file URL/code parser/ZIP).
- compileall Python بدون خطا.
- تست کامل پروژه در محیط ساخت هنگام جمع‌آوری تست‌ها به علت نصب نبودن SQLModel و pgvector متوقف شد. PostgreSQL/Runflare/Arvan end-to-end در محیط ساخت آزمایش نشده‌اند.

برای استقرار: اول از دیتابیس نسخهٔ پشتیبان تهیه کنید؛ `alembic upgrade head` اجرا شود؛ API و Worker هر دو باید از همین نسخه اجرا شوند.

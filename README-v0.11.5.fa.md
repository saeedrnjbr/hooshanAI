# Riton RAG v0.11.5 — automatic pgvector extension

در هنگام اجرای migration اختصاصی Riton، دستور `CREATE EXTENSION IF NOT EXISTS vector` اجرا می‌شود.

- جدول اصلی `document_versions` ساخته، حذف یا ALTER نمی‌شود.
- جدول `documents` موردنیاز نیست.
- فقط جدول‌های اختصاصی RAG ایجاد می‌شوند.
- ساخت افزونه به وجود pgvector روی سرور و مجوز CREATE EXTENSION برای کاربر دیتابیس وابسته است.
- اگر این شرایط برقرار نباشد، Startup با خطای قابل‌فهم متوقف می‌شود؛ Riton قادر به نصب بستهٔ سیستم‌عاملی pgvector روی سرور PostgreSQL نیست.
- اگر افزونه از قبل وجود داشته باشد، دستور IF NOT EXISTS چیزی را تغییر نمی‌دهد.

راه‌اندازی: `uv run alembic upgrade head` یا اجرای API با `AUTO_INIT_DB=true` (در صورت وجود تنظیم).

پس از فعال‌شدن extension، جدول‌های RAG ایجاد می‌شوند. برای دیتابیس اصلی قبل از مهاجرت بکاپ بگیرید.

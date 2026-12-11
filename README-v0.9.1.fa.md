# Riton v0.9.1 — اصلاح پایدار تشخیص ZIP

- هر ZIP معتبر غیر Office مستقل از `documents.file_name` و URL به‌عنوان `repo_zip` شناسایی می‌شود.
- DOCX و XLSX همچنان بر اساس ساختار داخلی‌شان پیش از ZIP مخزن تشخیص داده می‌شوند.
- آرشیوی که سورس قابل پشتیبانی ندارد با `repository_no_supported_files` خطا می‌دهد، نه `invalid_docx`.
- تست رگرسیون برای `file_name=sodoor` و ZIPهای بدون فایل قابل ایندکس اضافه شد.
- نسخه OpenAPI نیز `0.9.1` است. ویژگی‌های Hybrid Retrieval نسخه 0.9.0 حفظ شده‌اند.

## نصب و اجرای Worker درست

از مسیر نسخه جدید `.env` موجود را منتقل و این دستورات را اجرا کنید:

```bash
uv sync --python 3.12 --extra dev --extra code
uv run python -c "from app.main import app; print(app.version)"
uv run python -m app.worker --once
```

**مهم:** اگر Worker با launchd اجرا می‌شود، ممکن است هنوز از مسیر نسخه قدیمی اجرا شود. مسیر `ProgramArguments` در `~/Library/LaunchAgents/com.riton.rag-worker.plist` را بررسی کنید و Worker قدیمی را متوقف/دوباره نصب کنید. فقط به‌روزرسانی API یا Swagger کافی نیست.

برای تلاش مجدد از `POST /documents/1/rag-retry` یا پس از متوقف کردن Worker قدیمی، با SQL وضعیت را `pending` کنید. نیازی به migration جدید نیست.

این نسخه تست end-to-end با PostgreSQL و آروان در این محیط ندارد.

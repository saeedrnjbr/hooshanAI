# گزارش بررسی v0.11.0

- `python -m compileall -q app alembic tests main.py`: موفق.
- `pytest -q tests/test_document_versions.py tests/test_file_base_url.py tests/test_source.py tests/test_repository_detection.py tests/test_code_parser.py`: **112 passed**.
- اجرای کل suite با Python عمومی محیط در مرحله collection متوقف شد چون `sqlmodel` و `pgvector` نصب نبودند. از این رو تست‌های SQLModel و API به صورت اجراشده تأیید نشده‌اند.
- اجرای migration روی PostgreSQL واقعی و اتصال End-to-End آروان/Runflare: انجام نشده است.
- Migration `0007` به‌صورت محافظه‌کارانه orphan document_id و ناسازگاری هش را رد می‌کند؛ داده‌های قدیمی را حذف نمی‌کند.
- `documents` قبلی برای سازگاری تاریخی Alembic باقی می‌ماند اما مسیر عملیاتی از `document_versions` می‌خواند.
- تنها SHA-256 برای تشخیص زبان فایل سورس تک‌فایلی کافی نیست؛ بدون پسوند قابل استخراج، متن به‌صورت عمومی ذخیره می‌شود.

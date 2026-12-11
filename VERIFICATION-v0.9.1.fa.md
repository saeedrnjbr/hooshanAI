# بررسی نسخهٔ v0.9.1

- `python -m pytest -q tests/test_repository_detection.py tests/test_source.py tests/test_code_parser.py`: **88 passed**
- `python -m compileall -q app alembic scripts`: موفق
- تست full integration اجرا نشد: وابستگی `sqlmodel` در محیط ساخت موجود نبود، اتصال PostgreSQL/pgvector/Arvan تأیید نشده است.
- اصلاح به همراه تست‌های رگرسیون در سورس نسخه 0.9.1 قرار دارد.
- **احتیاط**: Workerهای قدیمی با launchd می‌توانند همچنان رفتار نسخه قدیم را اجرا کنند؛ هنگام ارتقا مسیر فایل plist بررسی شود.

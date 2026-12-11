# Verification — Riton Document & Codebase RAG v0.8.0

- Baseline: v0.7.0 ZIP (کد فایل‌های اصلی همان پروژه و migrationهای 0001 تا 0005 حفظ شده‌اند).
- `python -m compileall -q app alembic`: موفق.
- `python -m pytest tests/test_code_parser.py tests/test_file_base_url.py tests/test_source.py -q`: **96 passed**.
- تست‌های parser: Python AST، symbol کلاس/متد، import/call، source line references، ZIP با یک ریشه، حذف فایل‌های مخفی/کلید/`node_modules`، traversal، فایل باینری، تقسیم line-based، و Git بدون shell با stub subprocess.
- تست `identify_document` برای `.py` و `.zip` با محتوای واقعی: موفق.
- تست اجرای واقعی Git clone از اینترنت: انجام نشده.
- تست Tree-sitter روی زبان‌های TS/JS/Go/Java/C#/Rust با dependency نصب‌شده: انجام نشده (کتابخانه در محیط ساخت موجود نبود).
- تست اجرای migration `0006` و پرس‌وجوهای SQLModel روی PostgreSQL واقعی: انجام نشده (SQLModel، pgvector و psycopg در محیط ساخت نصب نبودند).
- تست Embedding آروان و گفتگو end-to-end در همین نسخه: انجام نشده؛ کد قبلی حفظ شده اما تست دوباره لازم است.
- فایل `uv.lock` در ورودی v0.7.0 وجود نداشت و در خروجی هم تولید نشده؛ اولین `uv sync --extra code` نیازمند دسترسی به index پکیج‌ها است.

**هشدار:** تا زمانی که آزمون integration روی PostgreSQL و Worker و Git remote در محیط مقصد پاس نشده است، این بسته را روی دیتابیس production نصب نکنید.

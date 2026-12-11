# بررسی Riton v0.9.0

- `python -m compileall -q app tests`: موفق
- `python -m pytest -q tests/test_code_parser.py tests/test_repository_detection.py tests/test_source.py`: 86 passed
- بررسی مستقل بدون وابستگیِ الگوریتم Node/resolve/graph/RRF: موفق
- آزمون end-to-end بازیابی/Swagger/PostgreSQL/Arvan انجام نشده است؛ در Runtime ساخت، پکیج `pgvector` نصب نبود.
- Tree-sitter اختیاری در محیط ساخت نصب نبود؛ بنابراین استخراج واقعی call برای TS/JS با grammar مربوطه هنوز تست نشده است.
- راه‌اندازی محیط کامل: `uv sync --python 3.12 --extra dev --extra code` و سپس `uv run pytest -q tests/test_hybrid_code_retrieval.py tests/test_retrieval.py`.
- برای اسناد سورسی که قبلاً `ready` بودند، پس از ارتقا باید ایندکس و embedding به‌روزرسانی شود تا کاتالوگ فراخوانی‌های جدید ساخته شود.

**محدودیت معماری:** این پیاده‌سازی RRF و پیمایش ایستای call است، نه تحلیل کامل runtime/call graph. scan اولیهٔ کاتالوگ در تعداد رکورد محدود می‌شود؛ در پروژهٔ بزرگ امکان جاافتادن symbol وجود دارد.

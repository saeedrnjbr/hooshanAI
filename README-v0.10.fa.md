# Riton v0.10 — گزارش تغییرات و محدودیت‌ها

- اضافه شدن SSE واقعی و chunk به chunk از Arvan در `app/services/ai.py` (پشتیبانی از `stream=true`، پایان `[DONE]`، تشخیص قطع زودهنگام و finish_reason نامعتبر).
- APIهای جدید `POST /ask/stream` و `POST /conversations/{conversation_id}/messages/stream`.
- منابع قبل از توکن‌ها و اعلام نتیجهٔ معتبر تنها در `done`؛ از ثبت پاسخ ناقص در تاریخچه جلوگیری می‌شود.
- حفظ Hybrid Retrieval و اصلاح ZIP/`invalid_docx` از نسخهٔ 0.9.1 بدون تغییر در فایل‌های مرتبط.
- بدون migration جدید؛ مدل‌های دیتابیس تغییر نکرده‌اند.

## نتیجهٔ بررسی

- `python -m pytest -q tests/test_ai.py tests/test_streaming_ai.py`: **65 passed**.
- `python -m compileall -q app`: موفق.
- به علت نبود `sqlmodel` و `pgvector` در محیط آزمون، تست end-to-end مسیرهای FastAPI، DB و مکالمه اجرا نشده؛ همچنین اتصال زنده به آروان تست نشده است. اجرای این موارد روی Mac و محیط آزمایشی ضروری است.
- `test_repository_detection.py` و اصلاح `app/services/source.py` از v0.9.1 حفظ شده‌اند اما در این محیط به علت وابستگی‌های نصب‌نشده دوباره اجرا نشده‌اند.

## قرارداد SSE

`event: sources` -> `data: {"items":[...]}`

`event: token` -> `data: {"text":"..."}`

`event: done` -> `data: {"status":"answered","answer":"...",...}`

`event: error` -> `data: {"code":"...","message":"..."}`

حتی اگر `token`هایی دریافت شده باشند، وقوع `error` به معنی نامعتبر بودن پاسخ نهایی است. برای مکالمات تنها هنگام `done` رکوردها commit شده‌اند.

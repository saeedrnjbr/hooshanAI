# Riton RAG v0.11.10 — SSE readable chunks and diagnostics

- گروه‌بندی deltaهای بسیار کوچک Gemini/Arvan به قطعات خوانا در مرز واژه/نشانه‌گذاری با سقف ۶۴ کاراکتر و بدون تغییر متن نهایی.
- اعمال به هر دو `/ask/stream` و `/conversations/{id}/messages/stream`.
- ثبت زمان دریافت اولین محتوای AI و مدت کل استریم در log با عنوان `riton.streaming`؛ بدون ثبت محتوای سؤال یا کلید API.
- قرارداد SSE ثابت: `sources`، `token`، `done`، `error`. پاسخ تنها بعد از رویداد `done` کامل محسوب می‌شود.
- اگر فاصلهٔ زیادی میان `sources` و اولین `token` وجود دارد، با لاگ `AI stream first content after ...s` می‌توان تأخیر سرویس‌دهنده را از مسئلهٔ نمایش کلاینت تفکیک کرد.
- تغییر دیتابیس و ایندکس‌گذاری لازم نیست.

برای آزمایش: `curl -N -H 'Content-Type: application/json' -d '{"question":"سلام"}' https://YOUR_DOMAIN/ask/stream` (اگر request body فیلدهای بیشتری لازم داشت طبق schema ارسال کنید). توجه: Swagger UI لزوماً نمایش مناسبی برای SSE ندارد.

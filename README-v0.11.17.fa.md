# Riton RAG v0.11.17 — تولید آزمون در Worker

این نسخه `POST /quizzes` را غیرهم‌زمان کرده است تا درخواست HTTP هنگام انتظار برای AI دچار 502 نشود.

## مراحل نصب روی Runflare

1. نسخهٔ جدید را Deploy کن و از فعال‌بودن `DATABASE_URL`، `AI_API_KEY` و مهاجرت خودکار دیتابیس (`AUTO_INIT_DB=true`) مطمئن شو.
2. اگر مهاجرت خودکار غیرفعال است، جداگانه `alembic upgrade head` را اجرا کن. **Migration 0003 صرفاً جدول `rag_learning_quizzes` متعلق به Riton را به‌روزرسانی می‌کند؛ `documents` و `document_versions` تغییر نمی‌کنند.**
3. یک Worker مستقل از وب راه‌اندازی کن: `python -m app.worker` (اجرای دائمی)، یا از Cron Job با `python -m app.worker --once` استفاده کن. هر نوبت `--once` فقط یکی از Jobهای صف اسناد/آزمون را انتخاب می‌کند.
4. آزمون بساز: `POST /quizzes` با همان بدنهٔ قبل. پاسخ فوری شامل شناسه، `status: generating`, `progress: {completed:0,total:N}` و `questions: []` است.
5. هر 2 تا 5 ثانیه `GET /quizzes/{id}` را فراخوانی کن. در زمان تولید، `completed` به‌تدریج افزایش می‌یابد. وقتی `status: ready` شد، `questions` قابل نمایش است.
6. پاسخ‌های کاربر را پس از `ready` شدن به `POST /quizzes/{id}/submit` بده و با `GET /quizzes/{id}/result` کارنامه را دریافت کن.

## وضعیت و تحمل خطا

- `generating`: آزمون در صف یا در حال تولید است؛ `questions` تا تکمیل مخفی است.
- `ready`: تمام سؤال‌ها ذخیره شده‌اند و آزمون قابل پاسخ‌دادن است.
- `failed`: آخرین پردازش شکست خورده است؛ `error_code` فقط شناسهٔ خطا، بدون متن یا اطلاعات خصوصی است. Worker تا سقف `RAG_MAX_ATTEMPTS` تلاش مجدد زمان‌بندی‌شده انجام می‌دهد.
- Worker با تراکنش `FOR UPDATE SKIP LOCKED` یک Job را claim می‌کند. Lease اختصاصی و توکن مالکیت مانع نوشتن نتایج Worker قدیمی بعد از تحویل Job به Worker جدید می‌شوند.
- سوال‌ها دسته‌ای (تا سه سؤال) تولید و ثبت می‌شوند، لذا در Retry فقط سؤال‌های باقی‌مانده ساخته می‌شوند.
- مدت Lease از متغیر اختیاری `QUIZ_WORKER_LEASE_SECONDS` (پیش‌فرض 1800 ثانیه) قابل تنظیم است؛ باید بزرگ‌تر از طولانی‌ترین تماس AI و فاصلهٔ ثبت batch باشد.
- API ایجاد آزمون دیگر فراخوانی AI ندارد. Worker همان `DATABASE_URL` و `AI_API_KEY` سرویس API را لازم دارد.

### نمونهٔ درخواست
```json
{
  "title": "آزمون اسناد بیمه",
  "document_ids": ["00106adb-ad9a-490e-a6bc-8649f9475263"],
  "question_count": 10,
  "difficulty": "medium"
}
```

### یادداشت سازگاری
- آزمون‌های ساخته‌شده در `v0.11.16` در Migration به وضعیت `ready` منتقل می‌شوند.
- هیچ تغییر یا Migration روی جداول بیرونی `documents` و `document_versions` اعمال نمی‌شود.
- `GET /quizzes/{id}` فقط بعد از `ready` شدن سؤال‌ها را برمی‌گرداند و کلید جواب افشا نمی‌شود.

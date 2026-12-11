# Riton RAG v0.11.13 — اصلاح شناسهٔ اسناد در Conversation

## قرارداد شناسه‌ها

`document_ids` در API مکالمه و `/ask` همیشه باید شامل `public.document_versions.id` باشد، نه `document_versions.document_id` مربوط به سند والد. علت: `document_chunks.document_id` مستقیماً `document_versions.id` را نگه می‌دارد.

- ایجاد مکالمه دارای سند: `POST /conversations` با `document_ids` حاوی شناسه‌های نسخه، پیش از ذخیره با `document_versions.id` اعتبارسنجی می‌شود. شناسهٔ ناشناخته با کد `invalid_document_version_ids` و HTTP 422 رد می‌شود.
- مکالمهٔ عادی: `document_ids: []` یا حذف فیلد مجاز است.
- اصلاح مکالمهٔ قبلی بدون حذف تاریخچه: `PATCH /conversations/{conversation_id}` با Body زیر و همان هدرهای احراز هویت قبلی:

```json
{"document_ids":["00106adb-ad9a-490e-a6bc-8649f9475263"]}
```

- در مسیرهای ارسال پیام معمولی و SSE، شناسه‌های نسخهٔ ذخیره‌شده کنترل می‌شوند؛ شناسهٔ اشتباه به‌جای `no_context` خطای مشخص می‌دهد. در SSE خطا از نوع `event: error` است.
- تغییر در `document_versions`، جدول‌ها، Alembic و ایندکس‌ها انجام نشده و Migration لازم نیست.
- اگر چند نسخه برای یک سند والد وجود دارد، سرویس به‌طور خودکار نسخه‌ای را حدس نمی‌زند؛ باید UUID نسخهٔ موردنظر صریحاً فرستاده شود.

## نمونه

```http
PATCH /conversations/dcfa6f99-be82-463f-a6f0-cb4a5fa63835
Content-Type: application/json
X-API-Key: YOUR_API_KEY
X-User-ID: YOUR_TRUSTED_USER_ID
```

```json
{"document_ids":["00106adb-ad9a-490e-a6bc-8649f9475263"]}
```

در ادامه می‌توان با `POST /conversations/{id}/messages/stream` پیام را ارسال کرد.

توجه: این نسخه در محیط مستقل از Runflare با تست‌های مستقل قرارداد و validator بررسی شده است؛ تست زندهٔ PostgreSQL / Arvan در محیط انتشار انجام نشده است.

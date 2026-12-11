# Riton RAG v0.11.1 — FILE_BASE_URL تنها تنظیم دانلود

- جدول منبع: `document_versions`؛ فیلد `sha256` نام فایل است و `rag_status` حفظ شده است.
- ساخت URL دانلود: `FILE_BASE_URL` + `/` + مقدار `sha256`.
- `SOURCE_SHA256_URL_TEMPLATE` از کد، `.env.example` و تست‌ها حذف شد.
- اعتبارسنجی SHA-256 محتوای فایل همچنان فعال است؛ نام فایل باید هش واقعی محتوا باشد.
- نیاز به Migration جدید نیست.
- پس از ارتقا API و Worker را هر دو با نسخه جدید اجرا کن.

```dotenv
FILE_BASE_URL=https://files.example.com/uploads/
```

# Riton v0.11.15 — عنوان فارسی سند در استنادها

منبع نمایش استناد: `public.documents.title` (فقط SELECT).

ارتباط: `document_chunks.document_id = document_versions.id` و سپس
`document_versions.document_id = documents.id`.

- به هیچ‌یک از دو جدول خارجی `documents` و `document_versions` هیچ DDL/DML نوشته نمی‌شود.
- در پاسخ‌ها، استریم، Conversation و منبع‌های ذخیره‌شده، فیلد جدید `document_title` نمایش داده می‌شود.
- `file_name` برای سازگاری قبلی حفظ شده و اگر عنوان در دسترس نباشد، fallback است.
- برای پیام‌های قبلی که فقط استناد تبدیل‌شده ذخیره شده، بازنویسی خودکار انجام نمی‌شود.
- برای عنوان جدید نیاز به re-index نیست، ولی لازم است سرویس به `documents` دسترسی SELECT داشته باشد.

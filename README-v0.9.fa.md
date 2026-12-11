# Riton RAG v0.9.0 — Hybrid Code Retrieval

این نسخه بر پایهٔ v0.8.1 است و مسیر `POST /ask` و پیام‌های جدید conversation را به Hybrid Retrieval متصل می‌کند.

## مراحل
1. جستجوی embedding موجود با `pgvector` (بدون تغییر مدل embedding)
2. انتخاب symbolهای مرتبط با نام دقیق / پسوند نام و فایل‌های یافت‌شده در جستجوی معنایی
3. پیمایش دوطرفهٔ روابط `call` که هدف آن‌ها **بدون ابهام** به symbol موجود resolve شود
4. بازیابی chunkهای همان فایل/شماره‌خط از generation فعال (بدون ارسال مستقیم متن CodeFile به مدل)
5. ادغام دو رتبه با Reciprocal Rank Fusion (RRF)، حذف تکرار و محدودیت context، سپس ارسال به Gemini

جستجوی بدون symbol همچنان با روش سابق انجام می‌شود. اگر embedding در مخزن موجود نباشد اما symbol از قبل ایندکس شده باشد، بازیابی symbol می‌تواند context تولید کند. مدل همچنان فقط اطلاعات منبع را استفاده می‌کند.

## تنظیمات `.env`

```dotenv
CODE_HYBRID_SEARCH_ENABLED=true
CODE_GRAPH_MAX_DEPTH=2
CODE_GRAPH_MAX_NODES=40
CODE_VECTOR_TOP_K=15
CODE_SYMBOL_TOP_K=10
CODE_RERANK_TOP_K=12
CODE_CATALOG_SCAN_LIMIT=5000
CODE_CHUNKS_PER_FILE_SCAN=150
CODE_CHUNKS_PER_SYMBOL=3
```

پارامترهای بالا سقف scan دارند؛ برای مخازن بزرگ، جستجو در فهرست symbolها کامل نیست. برای برگشت به رفتار قبلی: `CODE_HYBRID_SEARCH_ENABLED=false`.

**محدودیت:** Dependency Graph از داده‌های ایستای فعلی جدول `code_dependencies` استفاده می‌کند. در v0.9 استخراج `call_expression` برای زبان‌های دارای grammar سازگار با Tree-sitter افزوده شده است؛ اما در صورت نبود بستهٔ `--extra code` یا grammar مربوط، رابطهٔ `call` استخراج نمی‌شود و تحلیل چندفایلی هنوز کامل نیست. به‌خصوص نام‌های مبهم، DI، dynamic import و runtime reflection resolve نمی‌شوند. Reranking در این نسخه RRF است، نه cross-encoder یا reranker مدل زبانی. هیچ ادعایی دربارهٔ «تمام فراخواننده‌ها» یا اثر قطعی تغییر ارائه نمی‌شود.

## نصب

```bash
uv sync --python 3.12 --extra dev --extra code
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Migration جدید لازم نیست (همان جدول‌های `0006_code_catalog` استفاده شده است). برای استفاده از ایندکس‌های موجود، ابتدا وضعیت `rag_status=ready` و تولید embedding را چک کنید.

## به‌روزرسانی کاتالوگ مخازن قبلی

به‌دلیل تغییر نسخهٔ parser، برای ثبت callهای جدید باید مخازن قبلی را مجدداً index و embed کنید (مثلاً از endpoint موجود `/documents/{id}/index` یا requeue برای Worker). صرفاً Restart کردن سرور روابط جدید را تولید نمی‌کند.

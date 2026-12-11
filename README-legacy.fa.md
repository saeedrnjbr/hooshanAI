# Riton Document RAG - v0.6.0

FastAPI + SQLModel + PostgreSQL/pgvector + Arvan AI, with **XLSX, PDF and DOCX** ingestion, structure-aware parent/child chunking, embedding, semantic search, and referenced answers. No Docker.

## Prerequisites

- Python 3.12+, [`uv`](https://docs.astral.sh/uv/), running PostgreSQL with `pgvector` available.
- Optional only for scanned PDFs: to OCR pages, install **Tesseract** and language packs for `fas` and `eng`. On Debian/Ubuntu: `sudo apt install tesseract-ocr tesseract-ocr-fas tesseract-ocr-eng`. On other platforms install matching packages from your distribution. Verify with `tesseract --list-langs`. OCR requires external system binaries and does not run solely by installing Python packages.
- **PyMuPDF** is the fast default for PDF text, font/layout and tables. A **Docling** backend is optional for more advanced PDF structure recognition. It has AGPL/commercial licensing; review compatibility before proprietary distribution. Complex multi-column layouts, borderless tables, equations and images may not extract reliably. OCR quality varies substantially by scan and language.

## Install with uv (non-Docker)

This release does not ship `uv.lock`, because the build environment could not reach PyPI to resolve the new XLSX dependency reliably. On a machine with PyPI access, from this directory run:

```bash
uv sync --python 3.12 --extra dev
cp .env.example .env
```

`uv sync` will generate a fresh `uv.lock`. Keep it under version control; on subsequent installs use `uv sync --locked --extra dev` and `uv run ...`.

Edit `.env` with real PostgreSQL and Arvan settings. Never commit real API keys. Variables:

```dotenv
DATABASE_URL=postgresql+psycopg://USER:PASSWORD@localhost:5432/DATABASE
AUTO_INIT_DB=true
API_KEY=your-internal-service-key
AI_API_KEY=your-arvan-secret
AI_BASE_URL=https://api.arvancloudai.ir/v1
AI_EMBEDDING_MODEL=Embedding-3-Large
AI_CHAT_MODEL=Gemini-3.1-Flash-Lite-Preview
PDF_PARSER_BACKEND=pymupdf
PDF_OCR_ENABLED=false
PDF_OCR_LANGUAGE=fas+eng
PDF_OCR_DPI=200
PDF_MAX_PAGES=500
```

Create/enable the PostgreSQL extension (`CREATE EXTENSION IF NOT EXISTS vector;`) using an account with permission. The target database itself must already exist. With `AUTO_INIT_DB=true`, the API creates an absent `documents` table and runs tracked migrations for chunk and embedding tables; existing compatible `documents` records are preserved.

Start:

```bash
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Swagger: `http://127.0.0.1:8000/docs`. Authenticate using `X-API-Key` equal to `API_KEY`.

## Document intake and format detection

`documents` contains `id`, `file_name`, `file_path`. `file_path` is a full **HTTP/HTTPS URL**; public/private/localhost IPs are supported as in the prior version. The service detects actual **DOCX, PDF or XLSX bytes** independently of extension or content-type and rejects other types. No extra API arguments are needed for PDF.

Example record:

```sql
INSERT INTO documents (file_name, file_path)
VALUES ('policy.pdf', 'https://your-domain.example/uploads/policy.pdf')
RETURNING id;
```

Index one document (downloads PDF, DOCX or XLSX, builds chunks and embeddings):

```bash
curl -X POST 'http://127.0.0.1:8000/documents/1/index' \
  -H 'X-API-Key: your-internal-service-key' \
  -H 'Content-Type: application/json' -d '{}'
```

Use existing endpoints without changes:

```bash
curl -X POST 'http://127.0.0.1:8000/search' \
  -H 'X-API-Key: your-internal-service-key' -H 'Content-Type: application/json' \
  -d '{"query":"What are the leave rules?","document_ids":[1],"top_k":5,"include_parent":true}'

curl -X POST 'http://127.0.0.1:8000/ask' \
  -H 'X-API-Key: your-internal-service-key' -H 'Content-Type: application/json' \
  -d '{"question":"What are the leave rules?","document_ids":[1],"top_k":5}'
```

`POST /documents/{id}/chunk` chunks only; `/documents/{id}/embed` adds vectors to existing chunks. Source URLs are downloaded again for `/index` or `/chunk`. Source/version hashes keep unchanged document chunks stable; change in parser version or OCR settings produces a new fingerprint for PDF.

## Optional Docling layout backend

When higher-fidelity table and layout parsing is needed, install the optional dependency and switch the parser:

```bash
uv sync --extra dev --extra docling
```

In `.env` set `PDF_PARSER_BACKEND=docling`, then restart API. Subsequent invocations use Docling to convert PDF bytes locally (the URL is still downloaded by the existing downloader). Docling's first execution may fetch its own OCR/layout model weights and consumes more RAM and CPU than the default parser. Its OCR uses Docling's selected OCR engine (configured from Docling options) rather than the Tesseract-only default parser. **The optional Docling path could not be run end-to-end in the build environment**, so validate it on your own PDFs and adjust the extra dependency versions if needed.

## PDF extraction behavior and limits

- Native PDF text blocks are extracted in reading order approximately by Y then X and may be inaccurate for multi-column layouts. Text font size/boldness is used **heuristically** to infer headings; this is not equivalent to DOCX heading styles.
- Line-detected PDF tables are extracted as row/column data with their bounding rectangles. Unmarked first rows are *not* automatically assumed headers. Borderless/merged/complex tables may be flattened or missed.
- PDF source references include **one-based page numbers** (`pdf:page=2:block=3`, `pdf:page=4:table=1`) and bounding rectangles via `source_spans[].attributes.page` and `.bbox`. Multi-page chunks may contain multiple source spans; inspect them rather than treating the whole chunk as one page.
- When a page contains very little native text, OCR is attempted only if `PDF_OCR_ENABLED=false`. Requires Tesseract and selected language files; failing OCR returns `pdf_ocr_unavailable`. OCR does not infer heading hierarchy or reconstruct tables. If OCR is disabled, no-text pages are warned about and may cause `empty_document` if nothing else is extractable.
- PDF page count limit `PDF_MAX_PAGES`, downloaded bytes limit `MAX_FILE_BYTES`, and chunk limits remain in force. Encrypted PDFs without passwords are unsupported.
- Figures and charts are not semantically captioned; use a multimodal pipeline for diagrams. PDF text may contain incorrectly encoded fonts; test your actual corpus before relying on answer quality.

## Tests

```bash
uv run --extra dev pytest -q
uv run --extra dev pytest tests/test_pdf_parser.py -q
```

Integration tests requiring PostgreSQL require `TEST_DATABASE_URL` to point at a **test database** with pgvector. The PDF tests generate small PDFs in memory and are self-contained, while scanned page OCR test requires installed Tesseract English data.

## Key packages

- `app/chunking/pdf_parser.py`: default PDF parser and optional OCR
- `app/chunking/docling_parser.py`: optional Docling PDF parser
- `app/chunking/parser.py`: original DOCX parser
- `app/services/source.py`: HTTP downloader and format detection
- `app/services/chunk_documents.py`: dispatch and chunk persistence
- `app/services/embeddings.py`, `app/services/retrieval.py`: unchanged Arvan/pgvector pipeline

## Security

The project continues to support private/network URLs per the preceding requirement. **Do not expose the indexing API to untrusted callers** without network-level restrictions: URLs stored in documents can cause server-side requests (SSRF). Keep `API_KEY` strong and configure network egress policy appropriately. Never store AI credentials in downloadable files.

---

## نسخه 0.5.0 - پشتیبانی XLSX به همراه Word و PDF

**بدون Docker، ویژه Python 3.12 و macOS:**

```bash
uv sync --python 3.12 --extra dev
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

فایل `uv.lock` در بسته حاضر نیست؛ اتصال به PyPI هنگام ساخت بسته برقرار نبود و برای جلوگیری از تحویل lock ناسازگار، باید در سیستم دارای اینترنت با `uv sync` ایجاد شود. پس از اولین نصب، از `uv run` استفاده کنید.

در `.env` مقدار `DATABASE_URL`، `AI_API_KEY` و `API_KEY` خودتان را بگذارید. کلید واقعی در پروژه منتشر نشده است. گزینه `AUTO_INIT_DB=true` migration جدید `0003_excel_storage` را نیز هنگام startup اجرا می‌کند. PostgreSQL و افزونه pgvector باید از قبل نصب و قابل استفاده باشند. نسخهٔ پیش‌فرض PDF OCR خاموش است (`PDF_OCR_ENABLED=false`).

### شناسایی و نگهداری Excel

فایل `.xlsx` از URL ثبت‌شده در `documents.file_path` دانلود می‌شود؛ شناسایی براساس ساختار داخل ZIP است، نه پسوند URL. نسخهٔ حاضر `.xls` قدیمی را نمی‌خواند. Excel parser از `openpyxl` استفاده می‌کند و فرمول‌ها را **محاسبه نمی‌کند**: مقدار cached قبلی، در صورت وجود، به‌عنوان داده ثبت می‌شود و در صورت نبود مقدار cache، warning تولید می‌شود. در نتیجه محاسبات روی مقادیر cached ناموجود، به‌طور ساختگی پر نمی‌شوند.

- هر ناحیهٔ داده‌ای در worksheet به‌عنوان جدول مستقل ذخیره می‌شود؛ Excel Tableهای صریح، اولویت دارند. ناحیهٔ بدون Table براساس ردیف‌های متوالی تشخیص داده می‌شود و اولین ردیف غیرخالی را header فرض می‌کند.
- جدول‌ها به `document_chunks` برای embedding آروان وارد می‌شوند، همراه با سرستون و شمارهٔ ردیف/ستون در source spans.
- ساختار در `excel_sheets`، `excel_rows` و `excel_relations` با `SQLModel` ذخیره می‌شود. در هر ردیف، مقدار نوع‌دار با *حرف ستون* (A/B/C) نگهداری می‌شود؛ نام‌های تکراری ستون باعث جابه‌جایی داده نمی‌شوند.
- ارتباط بین Sheetها **فقط برای ارجاع‌های صریح فرمول‌های قابل‌تشخیص** در `excel_relations` ثبت می‌شود. تطبیق ستون‌های هم‌نام به‌معنای داشتن foreign key نیست و به‌صورت خودکار رابطهٔ معتبر فرض نمی‌شود.
- تمام تغییرات دادهٔ ساختاریافته و چانک‌ها داخل یک تراکنش ذخیره می‌شوند. در پردازش PDF/DOCX، دادهٔ ساختاریافتهٔ Excel نسل قبلی همان شناسه پاک می‌شود.

### APIهای Excel

برای ساخت chunk و بردار، همان endpoint قبلی را صدا بزنید:

```bash
curl -X POST http://127.0.0.1:8000/documents/123/index \
  -H 'X-API-Key: YOUR_SERVICE_API_KEY' -H 'Content-Type: application/json' -d '{}'
```

برای فقط ساخت چانک و دادهٔ ساختاریافته، بدون هزینهٔ embedding:

```http
POST /documents/123/chunk
```

مشاهدهٔ Sheetها و جدول‌ها:

```http
GET /documents/123/excel/sheets
```

مشاهدهٔ ارجاع‌های فرمولی میان Sheetها:

```http
GET /documents/123/excel/relations
```

ردیف‌های محصول با `product_id=102` (برای Sheetهای دارای چند ناحیه باید `range_ref` را هم تعیین کنید):

```bash
curl -X POST http://127.0.0.1:8000/documents/123/excel/query \
  -H 'X-API-Key: YOUR_SERVICE_API_KEY' -H 'Content-Type: application/json' \
  -d '{"sheet":"Products","column":"product_id","equals":102,"operation":"rows","limit":50}'
```

جمع عددی ستون قیمت بدون اجرای SQL تولیدشده توسط مدل:

```json
{"sheet":"Products","operation":"sum","value_column":"price"}
```

گزینه‌های `operation` عبارت‌اند از `rows`, `count`, `sum`, `avg`, `min`, `max`. خروجی جمع، میانگین، حداقل و حداکثر برای حفظ دقت به‌شکل رشته Decimal است. سلول‌های غیرعددی از تجمیع کنار گذاشته می‌شوند و تعدادشان گزارش می‌شود. **در حال حاضر endpoint `/ask` همان بازیابی معنایی متنی را انجام می‌دهد؛ روتینگ خودکار سؤال به `/excel/query` یا join بین Sheetها هنوز پیاده نشده است**. برای محاسبات قطعی از endpoint ساختاریافته استفاده کنید.

محدودیت‌های استخراج: 100 Sheet، 50,000 ردیف فیزیکی در هر Sheet، 256 ستون و 250,000 سلول دارای مقدار در کل workbook. ردیف‌های چندجدولی کنار هم، merged headers چندسطحی، pivot و فرمول‌های پیچیده ممکن است نیاز به parser تخصصی‌تری داشته باشند. در این نسخه صحت فرمول‌ها و مقادیر محاسبه‌شده به‌روزرسانی نمی‌شوند.

اجرای تست‌های parser:

```bash
uv run --extra dev pytest tests/test_excel_parser.py -q
```


## نسخه 0.6.0 — چت چندمرحله‌ای با تاریخچه PostgreSQL

هر گفتگو و هر پیام در `conversations` و `conversation_messages` ذخیره می‌شود.
مدل از آخرین پیام‌های همان گفتگو برای تفسیر سؤال مبهم استفاده می‌کند. برای درخواست‌های
تبدیلی از نوع «همین رو خلاصه کن»، پاسخ قبلی و منابع ثبت‌شدهٔ آن به مدل داده می‌شود؛
جستجوی برداری جدید فقط برای پرسش مستقل/ادامهٔ موضوعی انجام می‌شود.

**امنیت چندکاربره:** `X-User-ID` تنها یک شناسه است، نه سازوکار احراز هویت. این API
با API_KEY مشترک نباید مستقیماً در اختیار کاربران غیرقابل‌اعتماد قرار گیرد.
بک‌اند اصلی باید JWT/session کاربر را تأیید و خودش `X-User-ID` را ست کند؛ هر
هدر ارسالی از مرورگر را حذف/جایگزین نماید. کلید API باید صرفاً در سرور باشد.

### نصب و اجرا در macOS بدون Docker

```bash
uv sync --python 3.12 --extra dev
# DATABASE_URL و AI_API_KEY در .env تنظیم شوند.
# AUTO_INIT_DB=true migration جدید را در startup اجرا می‌کند.
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

اگر `AUTO_INIT_DB=false` است، پیش از اجرای API:

```bash
uv run alembic upgrade head
```

### استفاده از API چت

در نمونه‌های زیر `X-User-ID: user-123` شناسه‌ای است که **فقط بک‌اند احراز هویت‌شده** تنظیم می‌کند.

```bash
curl -X POST http://127.0.0.1:8000/conversations \
  -H 'X-API-Key: change-me' -H 'X-User-ID: user-123' \
  -H 'Content-Type: application/json' \
  -d '{"title":"پرسش بیمه", "document_ids":[1]}'
```

از پاسخ، فیلد `id` را بردار و به جای `<conversation-id>` بگذار:

```bash
curl -X POST http://127.0.0.1:8000/conversations/<conversation-id>/messages \
  -H 'X-API-Key: change-me' -H 'X-User-ID: user-123' \
  -H 'Content-Type: application/json' \
  -d '{"question":"علت قاعده نسبی حق بیمه کسر شده چیست؟"}'

curl -X POST http://127.0.0.1:8000/conversations/<conversation-id>/messages \
  -H 'X-API-Key: change-me' -H 'X-User-ID: user-123' \
  -H 'Content-Type: application/json' \
  -d '{"question":"خب همین رو خلاصه کن"}'
```

پاسخ شامل `mode` (`retrieve` یا `follow_up`)، `assistant_message.content`،
`assistant_message.sources` و شناسه‌های پیام است. فیلد `document_ids` روی
خود گفتگو ذخیره می‌شود تا جستجو به اسناد مجاز محدود شود؛ اعتبارسنجی مجوز
دسترسی به اسناد باید در بک‌اند انجام شود.

برای خواندن سوابق:

```http
GET /conversations
GET /conversations/{conversation_id}
GET /conversations/{conversation_id}/messages?limit=50&after_sequence=0
DELETE /conversations/{conversation_id}
```

با حذف گفتگو، پیام‌ها هم با `ON DELETE CASCADE` پاک می‌شوند.
تنظیمات محدودکنندهٔ طول تاریخچهٔ ارسال‌شده به مدل:

```dotenv
CHAT_HISTORY_MAX_TURNS=6
CHAT_HISTORY_MAX_CHARS=12000
```

تاریخچهٔ کامل در PostgreSQL نگهداری می‌شود؛ فقط بخش محدودِ اخیر به مدل
فرستاده می‌شود. پیش از ارسال دادهٔ حساس به سرویس ثالث آروان، سیاست محرمانگی
و رضایت کاربران را در برنامهٔ اصلی بررسی کن.

**نکته:** `/ask` قبلی به‌صورت مستقل باقی می‌ماند؛ برای سابقه‌دار بودن از
`/conversations/{id}/messages` استفاده کن. مرحلهٔ فعلی streaming پاسخ،
خلاصه‌سازی دوره‌ای تاریخچهٔ بسیار طولانی و routing خودکار Excel SQL را ندارد.

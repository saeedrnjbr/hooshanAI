# Riton RAG v0.11.9

رفع خطای `invalid_ai_response` در استریم OpenAI-compatible: پیام نهایی `usage` با `choices: []` به عنوان رویداد غیرمتنی معتبر شناخته می‌شود.

این تغییر در `app/services/ai.py` روی `/ask/stream` و استریم مکالمه اثر دارد؛ نیاز به Migration یا ایندکس مجدد ندارد.

اگر خطا ادامه داشت، نمونهٔ غیرمحرمانهٔ raw SSE سرویس‌دهنده لازم است.

"""Check Arvan connectivity using short synthetic text, without a database."""

import argparse
import json

from pydantic import ValidationError

from app.config import get_settings
from app.errors import ServiceError
from app.services.ai import ArvanAI


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chat", action="store_true", help="Also make one small chat request.")
    args = parser.parse_args()
    try:
        settings = get_settings()
    except ValidationError:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_code": "invalid_configuration",
                    "message": "Configuration is invalid. Check the settings in .env.",
                }
            )
        )
        return 1
    result = {"embedding_model": settings.ai_embedding_model}
    try:
        with ArvanAI(settings) as provider:
            vectors = provider.embed(["این یک متن آزمایشی برای بررسی اتصال است."])
            result.update(status="ok", dimensions=len(vectors[0]))
            if args.chat:
                answer = provider.chat(
                    [
                        {"role": "system", "content": "پاسخ کوتاه به فارسی بده."},
                        {"role": "user", "content": "فقط بنویس: اتصال برقرار است."},
                    ]
                )
                result.update(chat_model=settings.ai_chat_model, chat_ok=bool(answer.strip()))
    except ServiceError as exc:
        result.update(status="error", error_code=exc.code, message=exc.message)
        print(json.dumps(result, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

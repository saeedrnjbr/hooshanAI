"""Real embedding-tokenizer counters; no embedding model is loaded here."""

import hashlib
import json
from functools import lru_cache
from importlib.metadata import version
from threading import Lock

from app.chunking.types import TokenCounter
from app.errors import ServiceError


class TiktokenCounter:
    def __init__(self, name: str):
        import tiktoken

        self.encoding = tiktoken.get_encoding(name)
        self._identity = f"tiktoken:{version('tiktoken')}:{self.encoding.name}:ordinary"

    @property
    def identity(self) -> str:
        return self._identity

    def count(self, text: str) -> int:
        # A document containing strings such as <|endoftext|> is still ordinary
        # source text. It must neither fail nor activate special tokens.
        return len(self.encoding.encode_ordinary(text))


class HuggingFaceCounter:
    def __init__(self, name: str, revision: str | None, local_files_only: bool):
        try:
            from transformers import AutoTokenizer
        except ImportError as exc:
            raise ServiceError(
                "tokenizer_dependency_missing",
                "Install the project with its 'hf' extra to use a Hugging Face tokenizer.",
                503,
            ) from exc

        self.tokenizer = AutoTokenizer.from_pretrained(
            name,
            revision=revision,
            local_files_only=local_files_only,
            trust_remote_code=False,
            use_fast=True,
        )
        if not self.tokenizer.is_fast:
            raise ServiceError(
                "unsupported_tokenizer", "A fast Hugging Face tokenizer is required.", 503
            )
        # Fingerprint actual vocabulary, normalizer, postprocessor and added
        # tokens, including local tokenizers and a mutable upstream 'main'.
        material = self.tokenizer.backend_tokenizer.to_str()
        settings = json.dumps(
            {
                "special_tokens": self.tokenizer.special_tokens_map,
                "padding_side": self.tokenizer.padding_side,
                "truncation_side": self.tokenizer.truncation_side,
            },
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        fingerprint = hashlib.sha256((material + settings).encode()).hexdigest()
        self._identity = (
            f"huggingface:{version('transformers')}:{name}:{revision or 'default'}:"
            f"{fingerprint}:special_tokens"
        )
        # Fast tokenizers mutate padding/truncation settings during __call__.
        # The counter is cached and shared by FastAPI's worker threads.
        self._lock = Lock()

    @property
    def identity(self) -> str:
        return self._identity

    def count(self, text: str) -> int:
        with self._lock:
            encoded = self.tokenizer(
                text,
                add_special_tokens=True,
                truncation=False,
                padding=False,
                return_attention_mask=False,
                return_token_type_ids=False,
                verbose=False,
            )
        return len(encoded["input_ids"])


@lru_cache(maxsize=8)
def get_tokenizer(
    backend: str = "tiktoken",
    name: str = "cl100k_base",
    revision: str | None = None,
    local_files_only: bool = False,
) -> TokenCounter:
    try:
        if backend == "tiktoken":
            return TiktokenCounter(name)
        if backend == "huggingface":
            return HuggingFaceCounter(name, revision, local_files_only)
        raise ServiceError("unsupported_tokenizer", "Unknown tokenizer backend.")
    except ServiceError:
        raise
    except Exception as exc:
        raise ServiceError(
            "tokenizer_unavailable",
            "The configured tokenizer could not be loaded. Check its name and local cache.",
            503,
        ) from exc

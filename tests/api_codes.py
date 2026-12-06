"""Every code the API can answer with, from its public contract (the OpenAPI document, GET /v1/openapi.json).

Keep in step with the API: the management routes' error codes (``ErrorCode``), the codes of a failed model or a
blocked inspection (``ModelErrorCode``), the blocker codes, and the inference route's codes (its error envelope,
a broken stream's ``error``, and the request log's ``error_code``).
"""

MANAGEMENT = (
    "not_signed_in", "invalid_api_key", "key_scope", "invalid_request", "name_taken", "model_limit", "insufficient_credits",
    "model_not_found", "key_not_found", "not_found", "rate_limit_exceeded", "idempotency_key_reused", "key_limit",
    "management_api_off", "server_error", "busy", "login_pending", "slow_down", "login_denied", "login_expired",
)
MODEL = ("repo_not_found", "not_deployable", "deploy_failed", "capacity", "insufficient_credits", "model_limit", "name_taken",
         "rate_limit_exceeded", "server_error")
BLOCKERS = ("gguf_only", "gguf_layout", "remote_code", "no_chat_template", "no_safetensors", "too_large", "lora_rank",
            "lora_added_tokens", "unreadable", "private_no_access")
INFERENCE = ("invalid_api_key", "insufficient_credits", "model_paused", "model_not_found", "model_not_ready", "model_unavailable",
             "busy", "rate_limit_exceeded", "context_length_exceeded", "timeout", "upstream_unreachable", "upstream_empty",
             "upstream_bad_json", "upstream_<status>", "stream_interrupted", "stream_time_limit", "rate_limited", "client_closed")
ALL = sorted(set(MANAGEMENT + MODEL + BLOCKERS + INFERENCE))

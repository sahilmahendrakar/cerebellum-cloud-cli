"""Text for the API's fields. Every line is built from fields the API returned; a missing field means no line."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from c2.text import clean

ENGINES = {"vllm": "vLLM", "llama.cpp": "llama.cpp"}
KINDS = {"full_finetune": "full fine-tune", "lora_adapter": "LoRA adapter"}
FEATURES = {"tool_calling": "tool calling", "image_input": "image input", "thinking": "thinking"}


def d(obj: Any, key: str) -> Dict[str, Any]:
    v = obj.get(key) if isinstance(obj, dict) else None
    return v if isinstance(v, dict) else {}


def s(obj: Any, key: str) -> Optional[str]:
    v = obj.get(key) if isinstance(obj, dict) else None
    return v if isinstance(v, str) and v else None


def n(obj: Any, key: str) -> Optional[float]:
    v = obj.get(key) if isinstance(obj, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def lst(obj: Any, key: str) -> List[Any]:
    v = obj.get(key) if isinstance(obj, dict) else None
    return v if isinstance(v, list) else []


def num(x: float, places: int = 2) -> str:
    text = f"{x:.{places}f}".rstrip("0").rstrip(".")
    return text or "0"


def usd(x: Optional[float]) -> str:
    if x is None:
        return "unknown"
    if x == 0:
        return "$0.00"
    if abs(x) >= 0.01:
        return f"{'-' if x < 0 else ''}${abs(x):,.2f}"
    digits = max(2, -math.floor(math.log10(abs(x))) + 1)
    return f"{'-' if x < 0 else ''}${abs(x):.{digits}f}".rstrip("0")


def detected(m: Dict[str, Any]) -> Optional[str]:
    kind = KINDS.get(s(m, "kind") or "")
    base = s(m, "base")
    params = n(m, "params_b")
    text = ""
    if kind and base:
        text = f"{kind} of {base}" if kind != "LoRA adapter" else f"LoRA adapter for {base}"
    elif kind:
        text = kind
    elif base:
        text = f"based on {base}"
    if params is not None:
        text = f"{text} ({num(params)}B parameters)" if text else f"{num(params)}B parameters"
    return text[:1].lower() + text[1:] if text else None


def weights(m: Dict[str, Any]) -> Optional[str]:
    w = d(m, "weights")
    fmt = s(w, "format")
    parts = [fmt.upper() if fmt == "gguf" else fmt] if fmt else []
    q, p = s(w, "quantization"), s(w, "precision")
    parts += [x for x in (p, q if q != p else None) if x]
    size = n(w, "size_gb")
    if size is not None:
        parts.append(f"{num(size, 1)} GB")
    return ", ".join(clean(x, 40) for x in parts if x) or None


def engine(m: Dict[str, Any]) -> Optional[str]:
    e = d(m, "engine")
    name = s(e, "name")
    if not name:
        return None
    text = ENGINES.get(name, clean(name, 40))
    if s(e, "shared_base"):
        text += f", on the shared base {clean(e['shared_base'], 120)}"
    elif e.get("shared") is True:
        text += " (shared engine)"
    return text


def size(m: Dict[str, Any]) -> Optional[str]:
    c = s(m, "size_class")
    return clean(c, 40).capitalize() if c else None


def price(m: Dict[str, Any]) -> Optional[str]:
    p = d(m, "price")
    i, o = n(p, "input_per_mtok"), n(p, "output_per_mtok")
    if i is None or o is None:
        return None
    return f"{usd(i)} in, {usd(o)} out per 1M tokens"


def features(m: Dict[str, Any]) -> Optional[str]:
    names = [FEATURES.get(f, clean(f, 40)) for f in lst(m, "features") if isinstance(f, str)]
    return ", ".join(names) or None


def step(m: Dict[str, Any]) -> Optional[str]:
    st = d(m, "step")
    label = clean(s(st, "label"), 80)
    if not label:
        return None
    k, of = n(st, "n"), n(st, "of")
    head = f"step {int(k)} of {int(of)}: " if k is not None and of is not None else ""
    detail = clean(s(st, "detail"), 60)
    return f"{head}{label[:1].lower() + label[1:]}" + (f", {detail}" if detail else "")


def parse_time(v: Any) -> Optional[datetime]:
    if not isinstance(v, str) or not v:
        return None
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def duration(seconds: float) -> str:
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds // 3600} h {(seconds % 3600) // 60} min"


def clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def date(v: Any) -> str:
    t = parse_time(v)
    return t.astimezone(timezone.utc).strftime("%Y-%m-%d") if t else "-"


def when(v: Any) -> str:
    t = parse_time(v)
    return t.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if t else "-"


def minutes(seconds: float) -> str:
    m = max(1, math.ceil(seconds / 60))
    return f"{m} min"

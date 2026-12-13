"""Node-local packing. The wire contract and evidence IDs are never rewritten."""

import json
import os
from collections import Counter

GROUP = {
    "items": "evidence",
    "evidence": "evidence",
    "identifier_focus": "experience",
    "sources": "evidence",
    "facts": "facts",
    "subtasks": "workers",
    "workers": "workers",
    "historical_memory": "memory",
    "experience": "experience",
    "question": "goal",
    "scope": "goal",
    "skill_context": "skill",
    "history": "history",
    "tool_results": "tools",
    "trace": "trace",
}


def pack(model, system, payload, *, policy=None):
    settings = model.settings
    enabled = os.getenv("RESEARCH_CONTEXT", "1") == "1" and settings.workbench_mode
    cap = settings.model_context_tokens - settings.model_output_tokens - 128
    original = json.dumps(payload, ensure_ascii=False)
    before = model.input_size(system, original)
    packed = dict(payload)
    removed = Counter()

    def encode(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    def size():
        return model.input_size(system, encode(packed))

    if enabled or policy:
        # Collapse exact duplicate records only. Never collapse similar, conflicting evidence.
        for name in ("history", "trace", "tool_results", "sources", "facts"):
            rows = packed.get(name)
            if isinstance(rows, list):
                unique = {encode(row): row for row in rows}
                if len(rows) != len(unique):
                    removed[name] += len(rows) - len(unique)
                    packed[name] = list(unique.values())
        # Soft limits borrow unused space. Compress oldest history and lowest ranked
        # memory items first, retaining the rule and full evidence objects.
        for key in ("trace", "history", "historical_memory", "experience"):
            if key not in packed or size() <= cap:
                continue
            field = packed[key]
            rows = field.get("items") if isinstance(field, dict) else field
            if isinstance(rows, list):
                keep = list(rows)
                while keep and size() > cap:
                    keep.pop(0 if key in ("trace", "history") else -1)
                    removed[key] += 1
                    packed[key] = {**field, "items": keep} if isinstance(field, dict) else keep
                if keep:
                    continue
            else:
                removed[key] += 1
            packed.pop(key)
        if "items" in packed and size() > cap:
            # In a grounding audit the quotation may be identical to its full context.
            # Keep the quotation inline; never remove surrounding qualifying material.
            audits = []
            for row in packed["items"]:
                if (
                    isinstance(row, dict)
                    and row.get("quote")
                    and row["quote"] == row.get("context")
                ):
                    row = {k: v for k, v in row.items() if k != "context"}
                    removed["identical_context"] += 1
                audits.append(row)
            packed["items"] = audits
        # Only unbound candidate passages may be evicted. Keep coverage per assignment.
        sources = packed.get("sources")
        if "assignments" in packed and isinstance(sources, list) and not packed.get("facts"):
            sources = packed["sources"] = list(sources)
            for index in reversed(range(len(sources))):
                if size() <= cap:
                    break
                cells = sources[index].get("cell_ids", [])
                if cells and not sources[index].get("priority") and all(
                    sum(c in s["cell_ids"] for s in sources) > 1 for c in cells
                ):
                    sources.pop(index)
                    removed["sources"] += 1
        if policy == "fact_draft":
            # Writer picks by ID. Keep required dimensions and entities represented and
            # preserve complete facts and citations in the graph, even when wire space runs out.
            facts = packed["facts"] = list(packed.get("facts", []))
            for index in reversed(range(len(facts))):
                if size() <= cap:
                    break
                row = facts[index]
                pair = (row["dimension"], row["entity"])
                if sum((f["dimension"], f["entity"]) == pair for f in facts) > 1 and not row.get("priority"):
                    facts.pop(index)
                    removed["facts"] += 1
    content = encode(packed) if enabled or policy else original
    after = model.input_size(system, content)
    empty = model.input_size("", "")
    parts = Counter(system=model.input_size(system, ""))
    for key, value in packed.items():
        parts[GROUP.get(key, "state")] += model.input_size("", encode({key: value})) - empty
    total = max(1, sum(parts.values()))
    composition = {
        "before": before,
        "after": after,
        "limit": cap,
        "reserve": settings.model_output_tokens,
        "margin": 128,
        "enabled": enabled,
        "budget_policy": policy,
        "blocked": after > cap,
        "components": dict(parts),
        "measure": "qwen_tokenizer" if settings.model_backend == "ollama" and not getattr(model, "byte_bound", False) else "utf8_byte_bound",
        "removed": dict(removed),
        "shares": {k: round(v / total, 5) for k, v in parts.items()},
        "evidence": [
            str(row.get("quote_ref") or row.get("source_id") or row.get("id") or "")[:32]
            for k in ("sources", "facts", "items")
            for row in packed.get(k, [])
            if isinstance(row, dict)
        ],
        "memories": [r["id"] for r in packed.get("historical_memory", {}).get("items", [])],
        "experiences": [r["id"] for r in packed.get("experience", [])],
    }
    if after > cap:
        from .local_llm import ContextBudgetExceeded

        exc = ContextBudgetExceeded("INPUT_WOULD_EXCEED_CONTEXT_BUDGET")
        exc.usage = {"context": composition}
        raise exc
    return content, composition

"""Render material the business research workers actually retrieved."""
from __future__ import annotations

import html
import re

from pydantic import BaseModel, ConfigDict, Field

from .evidence import merge_sources


class Recommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    action: str = Field(min_length=1, max_length=150)


class Recommendations(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Recommendation] = Field(max_length=3)


def retain_materials(sources, candidates, selected, limit):
    """Keep excerpts from explicit sources without renumbering verified claims."""
    materials = []
    for document_id in dict.fromkeys([*selected.get("document_ids", ()), *selected.get("snapshot_ids", ())]):
        matching = [source for source in candidates if source.get("document_id") == document_id]
        if matching:
            materials.append(max(matching, key=lambda source: len(source["excerpt"])))
            if document_id in selected.get("snapshot_ids", ()):
                attribution = next((source for source in matching if re.search(
                    r"\b(?:DOI|licen[cs]e|CC BY)\b|许可", source["excerpt"], re.IGNORECASE)), None)
                if attribution:
                    materials.append(attribution)
    materials = merge_sources([], materials, min(limit, 12))
    combined = merge_sources(sources, materials, limit)
    identities = {(source["locator"], source["excerpt"]) for source in materials}
    return combined, [source for source in combined if (source["locator"], source["excerpt"]) in identities]


def plain(value):
    escaped = html.escape(value, quote=False).replace("[", "&#91;").replace("]", "&#93;")
    return re.sub(r"[\\`*_~]", lambda match: "\\" + match[0], escaped)


def render_materials(materials, recommendations):
    lines = ["## 经营数据与原文依据", "", "以下摘录来自本任务明确选择、且由调研子任务实际取回的资料。"]
    for source in materials:
        lines.extend(("", f"### {plain(source['title'])} [{source['source_id']}]", ""))
        lines.extend(f"> {plain(line)}" for line in source["excerpt"].splitlines())
        if (source.get("provenance") or {}).get("provider") == "feishu":
            lines.extend(("", f"飞书原文与定位 {plain(source['locator'])}"))
    lines.extend(("", "## 经营建议", "", "以下为基于历史证据的建议。实施前需用当前数据复核。"))
    if recommendations:
        lines.extend(f"- {plain(item.action)} [{item.source_id}]" for item in recommendations)
    else:
        lines.append("- 本轮未生成可绑定到所选资料的建议。")
    return "\n".join(lines)

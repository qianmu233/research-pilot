import shutil
from pathlib import Path

import pytest

from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, ResearchOptions
from research_pilot.skill_registry import SkillRegistry

ROOT = Path(__file__).resolve().parents[1] / "research_pilot" / "skills"


@pytest.mark.parametrize(("question", "expected"), [
    ("为队列系统做技术选型", "technology-research"),
    ("综述论文方法、实验指标和局限", "academic-research"),
    ("分析销售额和畅销商品", "business-analysis"),
    ("上传 CSV 后做缺失值统计", "data-analysis"),
    ("请把这段文本写得更通顺", None),
])
def test_data_driven_router(question, expected):
    assert SkillRegistry(ROOT).select(question)[0] == expected


def test_progressive_loading_honors_registered_paths():
    registry = SkillRegistry(ROOT, disabled={"business-analysis"})
    name, route = registry.select("请检查论文局限")
    result = registry.context(name, "请检查论文局限", route)
    assert len(result["prompt"]["resources"]) == 1
    assert "all_instructions" not in result["prompt"]
    preload = registry.context(name, "请检查论文局限", route, preload=True)
    assert preload["prompt_bytes"] > result["prompt_bytes"]
    assert "business-analysis" not in preload["prompt"]["all_instructions"]
    with pytest.raises(ValueError, match="SKILL_RESOURCE_NOT_ALLOWED"):
        registry.resource(name, "references/../../policy.json")
    with pytest.raises(ValueError, match="SKILL_UNAVAILABLE"):
        registry.select("销售额", "business-analysis")


def test_new_skill_cached_version_and_recovery(tmp_path, monkeypatch):
    skills = tmp_path / "skills"
    shutil.copytree(ROOT, skills)
    ext = skills / "fleet-glossary"
    ext.mkdir()
    entry = ext / "SKILL.md"
    entry.write_text('---\nname: fleet-glossary\ndescription: Fleet unit glossary.\nmetadata:\n'
                     '  researchpilot-keywords: "fleet glossary"\n  version: "1"\n---\nRead fleet units.\n', "utf-8")
    invalid = skills / "illegal-entry"
    invalid.mkdir()
    (invalid / "SKILL.md").write_text("---\nname: a\nname: b\n---\nInvalid\n", "utf-8")
    monkeypatch.setenv("RESEARCH_SKILLS_ENABLED", "1")
    monkeypatch.setenv("RESEARCH_SKILLS_DIR", str(skills))
    config = Settings(data_dir=tmp_path / "db", workbench_mode=True)
    runtime = ResearchRuntime(config, interrupt_before=["retrieve"])
    task = runtime.create_task(CreateTask(question="Explain the fleet glossary",
                                          options=ResearchOptions(skill="auto")))
    runtime.run_task(task)
    saved = runtime.get_task(task)["research"]["skill"]
    assert saved["name"] == "fleet-glossary" and saved["capability"] == "documents"
    assert {d["code"] for d in runtime.skills.diagnostics} == {"SKILL_DUPLICATE_FIELD"}
    entry.write_text(entry.read_text("utf-8").replace('version: "1"', 'version: "2"'), "utf-8")
    runtime.skills.refresh()
    assert runtime.skills.changes[-1]["before"] == saved["sha256"]
    runtime.close()
    reopened = ResearchRuntime(config)
    try:
        reopened.run_task(task)
        result = reopened.get_task(task)
        assert result["status"] == "completed" and result["research"]["skill"] == saved
    finally:
        reopened.close()

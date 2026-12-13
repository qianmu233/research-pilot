from research_pilot.business_report_sections import Recommendation, render_materials, retain_materials
from research_pilot.evidence import validate_citations


def test_materials_only_include_selected_and_retrieved_evidence():
    retained = {"document_id": "other", "locator": "local:other", "title": "Other",
                "excerpt": "An existing claim", "source_id": "S1"}
    attachment = {"document_id": "sql", "locator": "local:sql", "title": "SQL ranking",
                  "excerpt": "The dataset contains 42 rows. Literal [S999]."}
    snapshot = {"document_id": "snapshot", "locator": "https://demo.feishu.cn/docx/Doc#block",
                "title": "Public source", "excerpt": "The source uses CC BY 4.0.",
                "provenance": {"provider": "feishu"}}
    sources, materials = retain_materials([retained], [retained, snapshot, attachment],
                                          {"document_ids": ["missing", "sql"], "snapshot_ids": ["snapshot"]}, 6)
    assert sources[0] == retained
    assert [(source["source_id"], source["document_id"]) for source in materials] == [
        ("S2", "sql"), ("S3", "snapshot"),
    ]
    markdown = render_materials(materials, [Recommendation(source_id="S2", action="Check source coverage")])
    assert "https://demo.feishu.cn/docx/Doc#block" in markdown
    assert "42 rows" in markdown and "Check source coverage [S2]" in markdown
    assert validate_citations(markdown, sources) == (True, "OK")

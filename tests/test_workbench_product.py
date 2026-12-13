import base64
import io
import zipfile

from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.files import extract
from research_pilot.model import MockResearchModel
from research_pilot.runtime import ResearchRuntime


def encoded(name, content):
    return {"name": name, "content_base64": base64.b64encode(content).decode("ascii")}


def test_attachment_scope_deduplication_archive_and_task_history(tmp_path):
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True, min_evidence=1))
    try:
        with TestClient(create_app(runtime)) as client:
            selected = encoded("合成演练说明.md", b"# Orchid-42\nOrchid-42 runs a recovery drill every 14 days.")
            task_parameters = {"question": "How often does the Orchid-42 recovery drill run?"}
            file = client.post("/api/files", json=selected).json()
            assert file["status"] == "ready" and file["chunks"] == 1
            assert "14 days" in file["preview"]
            duplicate = client.post("/api/files", json=selected | {"name": "duplicate.md"}).json()
            assert duplicate["duplicate"] is True and duplicate["document_id"] == file["document_id"]
            other = encoded("other.txt", b"Orchid-42 unrelated archived proposal requires recovery after 35 days.")
            client.post("/api/files", json=other).raise_for_status()
            assert client.get("/api/documents").json() == []
            task = client.post("/api/tasks", json=task_parameters | {"options": {
                "document_ids": [file["document_id"]], "model_calls": 3, "top_k": 2, "rounds": 1,
            }}).json()["task_id"]
            result = client.get(f"/api/tasks/{task}").json()
            assert result["status"] == "completed"
            assert {src["document_id"] for src in result["sources"]} == {file["document_id"]}
            assert result["usage"]["input_tokens"] is None
            assert client.get("/api/tasks").json()[0]["id"] == task
            assert client.post(f"/api/files/{file['document_id']}/archive").status_code == 200
            assert file["document_id"] not in {item["document_id"] for item in client.get("/api/files").json()}
            assert client.get(f"/api/tasks/{task}/report").json()["sources"] == result["sources"]
            invalid = client.post("/api/tasks", json=task_parameters | {
                "options": {"document_ids": [file["document_id"]]},
            })
            assert invalid.status_code == 400 and invalid.json()["detail"] == "SELECTED_DOCUMENT_UNAVAILABLE"
            no_documents = client.post("/api/tasks", json=task_parameters | {"options": {}}).json()["task_id"]
            assert client.get(f"/api/tasks/{no_documents}").json()["sources"] == []
    finally:
        runtime.close()


def test_file_errors_and_docx_text(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
          <w:body><w:p><w:r><w:t>Release walkthrough is held every 28 days.</w:t></w:r></w:p></w:body></w:document>''')
    monkeypatch.setattr("research_pilot.files.pdf_pages", lambda content: ["", "Page two documents the recovery drill cadence."])
    sections, _, page_count = extract({"format": "pdf", "name": "runbook.pdf"}, b"test")
    assert page_count == 2 and sections[0].source_ref == "runbook.pdf · 第 2 页"
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.post("/api/files", json=encoded("../source.md", b"abc")).json()["detail"] == "INVALID_FILENAME"
            assert client.post("/api/files", json=encoded("source.csv", b"abc")).json()["detail"] == "UNSUPPORTED_FILE_FORMAT"
            assert client.post("/api/files", json=encoded("broken.docx", b"abc")).json()["error"] == "INVALID_DOCX"
            parsed = client.post("/api/files", json=encoded("walkthrough.docx", buffer.getvalue())).json()
            assert parsed["status"] == "ready" and "28 days" in parsed["preview"]
    finally:
        runtime.close()


def test_cloud_requires_opt_in_and_rejects_over_budget_before_task_exists(tmp_path):
    settings = Settings(data_dir=tmp_path, workbench_mode=True, model_backend="deepseek",
                        model_name="deepseek-flash", model_api_key="off-network-test-placeholder",
                        model_base_url="https://api.deepseek.com", max_model_calls=8)
    runtime = ResearchRuntime(settings, model=MockResearchModel())
    try:
        with TestClient(create_app(runtime)) as client:
            body = {"question": "Which source describes the maintenance cadence?", "mode": "multi"}
            response = client.post("/api/tasks", json=body)
            assert response.status_code == 400 and response.json()["detail"] == "CLOUD_CONSENT_REQUIRED"
            response = client.post("/api/tasks", json=body | {"options": {"cloud_consent": True, "model_calls": 16}})
            assert response.status_code == 400 and response.json()["detail"] == "WORKBENCH_LIMIT_EXCEEDED"
            assert client.get("/api/tasks").json() == []
    finally:
        runtime.close()

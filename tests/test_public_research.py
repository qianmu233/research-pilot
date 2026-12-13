from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier, Event

from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.corpus import CorpusIndex, SourceDocument
from research_pilot.model import MockResearchModel
from research_pilot.retrieval import CorpusSearch, reciprocal_rank_fusion
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, IngestText, ResearchOptions, SubtaskSpec
from research_pilot.store import LocalStore, ModelCallBudgetExceeded

RAW = (b"# Recovery\n\n## Persist a thread\n"
       b"Use the checkpoint.thread-id setting to recover an in-progress worker. "
       b"Persist durable snapshots before external side effects so recovery can resume.\n")


def source(path="docs/recovery.md", revision="a", version="1.0"):
    return SourceDocument(repository="example/docs", revision=revision * 40, version=version,
                          path=path, title="Recovery guide", category="Python", license="MIT")


def test_release_and_revision_metadata_survives_incremental_index_and_api(tmp_path):
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, corpus_enabled=True))
    try:
        idx = runtime.corpus
        first = idx.index(source(), RAW, date(2026, 12, 5))
        assert idx.index(source(), RAW, date(2026, 12, 6))["fetched_at"] == "2026-12-05"
        assert idx.index(source("docs/duplicate.md"), RAW, date(2026, 12, 5))["status"] == "duplicate"
        hit = idx.search("checkpoint.thread-id")[0]
        assert hit["locator"].endswith("#L4-L4")
        assert hit["provenance"]["content_sha256"] == first["content_sha256"]
        other_release = idx.index(source(revision="b", version="2.0"), RAW + b"New API for v2.",
                                  date(2026, 12, 5))
        update = idx.index(source(revision="c"), RAW + b"Additional instructions for v1.",
                           date(2026, 12, 6))
        assert update["status"] == "updated"
        assert idx.summary()["documents"] == 2
        assert not idx.search("checkpoint", document_ids=[first["document_id"]])
        assert idx.search("checkpoint", document_ids=[other_release["document_id"]])[0][
            "provenance"]["version"] == "2.0"
        with TestClient(create_app(runtime)) as client:
            assert client.get("/api/corpus").json()["documents"] == 2
            assert client.get("/public-research").status_code == 200
            task = client.post("/api/tasks", json={"question": "Explain checkpoint.thread-id recovery"})
            result = client.get(f"/api/tasks/{task.json()['task_id']}").json()
            assert result["status"] == "completed"
            assert "provenance" in result["sources"][0]
    finally:
        runtime.close()


def test_rrf_combines_independent_ranks_without_duplicating_passage():
    def ranking(keys):
        return [{"chunk_id": key} for key in keys]

    result = reciprocal_rank_fusion(ranking("abc"), ranking("dbe"))
    assert result[0]["chunk_id"] == "b"
    assert len({row["chunk_id"] for row in result}) == len(result) == 5


def test_exact_project_hint_preserves_selected_documents_and_ambiguous_queries(tmp_path):
    store = LocalStore(tmp_path / "tasks.sqlite3")
    try:
        index = CorpusIndex(store)
        graph = source().model_copy(update={"repository": "langchain-ai/langgraph", "title": "LangGraph"})
        fast = source().model_copy(update={"repository": "fastapi/fastapi", "title": "FastAPI"})
        index.index(graph, RAW, date(2026, 12, 5))
        fast_id = index.index(fast, RAW + "\nFastAPI 任务恢复状态控制".encode(),
                              date(2026, 12, 5))["document_id"]
        search = CorpusSearch(index, target_project=True)
        assert {r["provenance"]["repository"] for r in search.search("LangGraph 任务恢复状态")} == {
            "langchain-ai/langgraph"
        }
        assert search.search("LangGraph 任务恢复状态", document_ids=[fast_id])[0]["document_id"] == fast_id
        assert index.target_documents("Compare LangGraph and FastAPI") == []
    finally:
        store.close()


def test_fixed_plan_uses_parallel_graph_without_reserving_supervisor_model_call(tmp_path):
    cfg = Settings(data_dir=tmp_path, workbench_mode=True, max_model_calls=8)
    runtime = ResearchRuntime(cfg)
    try:
        for technology in ("LangGraph", "FastAPI"):
            runtime.ingest_text(IngestText(title=technology,
                                          content=f"{technology} uses explicit task state and recovery."))
        plan = [SubtaskSpec(objective=name, scope="Recovery", dimensions=["recovery"], constraints=[],
                            queries=[name]) for name in ("LangGraph", "FastAPI")]
        task_id = runtime.create_task(CreateTask(question="Compare research recovery designs", mode="multi",
                                      options=ResearchOptions(fixed_plan=plan)))
        runtime.run_task(task_id)
        result = runtime.get_task(task_id)
        assert result["status"] == "completed"
        assert "supervisor_fixed:2" in result["trace"] and "research:2" in result["trace"]
        assert result["options"]["supplements"] == 0
        assert {row["objective"] for row in result["progress"]["subtasks"]} == {"LangGraph", "FastAPI"}
        assert not any(event["stage"] == "supervisor" for event in result["model_events"])
    finally:
        runtime.close()


def test_shared_atomic_budget_across_connections(tmp_path):
    filename = tmp_path / "tasks.sqlite3"
    stores = [LocalStore(filename) for _ in range(8)]
    try:
        task_id = stores[0].create_task(CreateTask(question="Test shared reservation budget"))
        barrier = Barrier(len(stores))

        def reserve(store):
            barrier.wait(timeout=5)
            try:
                number, _ = store.reserve_model_call(task_id, "assess", 4, 30)
            except ModelCallBudgetExceeded:
                return None
            store.finish_model_call(task_id, number, "failed", 0.1, {"total_tokens": 9})
            return number

        with ThreadPoolExecutor(len(stores)) as pool:
            accepted = [number for number in pool.map(reserve, stores) if number is not None]
        task = stores[0].task(task_id)
        assert sorted(accepted) == [1, 2, 3, 4]
        assert task["model_calls"] == 4
        assert sum(event["total_tokens"] for event in task["model_events"]) == 36
    finally:
        for store in stores:
            store.close()


def test_cancel_running_multi_prevents_further_reservations_and_publish(tmp_path):
    entered, released = Event(), Event()

    class SlowSupervisor(MockResearchModel):
        def generate_multi(self, schema, instruction, payload, timeout):
            entered.set()
            assert released.wait(5)
            return super().generate_multi(schema, instruction, payload, timeout)

    runtime = ResearchRuntime(Settings(data_dir=tmp_path, max_model_calls=8), model=SlowSupervisor())
    try:
        task_id = runtime.create_task(CreateTask(question="Research public checkpoint documents", mode="multi"))
        with ThreadPoolExecutor(1) as pool, TestClient(create_app(runtime)) as client:
            running = pool.submit(runtime.run_task, task_id)
            try:
                assert entered.wait(5)
                for _ in range(2):
                    assert client.post(f"/api/tasks/{task_id}/cancel").json()["status"] == "cancelled"
                assert client.post(f"/api/tasks/{task_id}/resume").status_code == 409
            finally:
                released.set()
            running.result(timeout=5)
            task = client.get(f"/api/tasks/{task_id}").json()
            assert task["status"] == "cancelled" and task["report"] is None
            assert task["model_calls"] == 1 and task["budget"]["remaining_model_calls"] == 7
    finally:
        released.set()
        runtime.close()

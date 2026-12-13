"""Add two real public snapshots to an ephemeral SQLite index. No changes to the source."""

import json
import sqlite3
import tempfile
from pathlib import Path

from research_pilot.cache_manager import CacheManager, cached_search
from research_pilot.corpus import CorpusIndex
from research_pilot.retrieval import CorpusSearch
from research_pilot.store import LocalStore


def run():
    source = sqlite3.connect("file:data/context-trial/tasks.sqlite3?mode=ro", uri=True)
    seed = json.loads(Path("data/context-trial/seed.json").read_text("utf8"))
    target = seed["task"]["sources"][0]["document_id"]
    (other,) = source.execute(
        "SELECT document_id FROM corpus_documents WHERE document_id<>? ORDER BY source_key LIMIT 1",
        (target,),
    ).fetchone()
    manager = CacheManager(enabled=True)
    with tempfile.TemporaryDirectory(dir="data") as folder:
        store = LocalStore(Path(folder) / "docs.db")
        try:
            index = CorpusIndex(store)
            search = CorpusSearch(index)

            def lookup():
                hits = cached_search(
                    manager,
                    search,
                    {"id": "probe", "access_scope": "public-test"},
                    "LangGraph Send generateJoke subjects",
                    5,
                    {},
                )
                return [h["document_id"] for h in hits]

            records = []
            for doc in (other, target):
                with store.conn:
                    store.conn.execute(
                        "INSERT INTO corpus_documents VALUES (?,?,?,?,?)",
                        source.execute(
                            "SELECT * FROM corpus_documents WHERE document_id=?", (doc,)
                        ).fetchone(),
                    )
                    store.conn.executemany(
                        "INSERT INTO corpus_chunks VALUES (?,?,?,?,?,?)",
                        source.execute("SELECT * FROM corpus_chunks WHERE document_id=?", (doc,)),
                    )
                    store.conn.executemany(
                        "INSERT INTO corpus_fts VALUES (?,?,?,?)",
                        source.execute(
                            "SELECT * FROM corpus_fts WHERE chunk_id IN "
                            "(SELECT chunk_id FROM corpus_chunks WHERE document_id=?)",
                            (doc,),
                        ),
                    )
                first = lookup()
                assert first == lookup()
                records.append(
                    {
                        "added": doc,
                        "hits": first,
                        "stats": manager.stats(["public-test"], name="rag")[0],
                    }
                )
            assert target not in records[0]["hits"] and target in records[1]["hits"]
            assert records[1]["stats"]["misses"] == 2 and records[1]["stats"]["hits"] == 2
            Path("docs/demo/context/refresh.json").write_text(json.dumps(records, indent=2), "utf8")
        finally:
            store.close()
            source.close()


if __name__ == "__main__":
    run()

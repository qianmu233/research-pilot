"""A separate BM25 corpus for business definitions and analysis methods."""
from datetime import date
import hashlib
from pathlib import Path

from .corpus import CorpusIndex, SourceDocument
from .store import LocalStore


class BusinessDocument(SourceDocument):
    @property
    def url(self):
        return "retail://knowledge/" + self.path


def open_knowledge(directory):
    store=LocalStore(directory/"retail-knowledge.sqlite3")
    corpus=CorpusIndex(store)
    folder=Path(__file__).with_name("retail_knowledge")
    for item in folder.glob("*.md"):
        raw=item.read_bytes()
        source=BusinessDocument(repository="qianmu233/research-pilot",revision=hashlib.sha1(raw).hexdigest(),version="retail-v1",
                 path=f"research_pilot/retail_knowledge/{item.name}",title=item.read_text("utf8").splitlines()[0].lstrip("# "),
                 category="retail",license="MIT",language="zh")
        corpus.index(source,raw,date(2026,12,13))
    return corpus

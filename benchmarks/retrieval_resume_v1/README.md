# ResearchPilot 简历检索质量对照

在相同 533 篇语料与 13,648 个可引用切片上，完成 240 道双语查询、五种方案的 CPU 对照。新独立集含 108 道查询，其中 104 道计入质量。英文 BGE 在全量及新独立集的 Recall@5、MRR@5、Recall@10 均最高。关键词 P95 最低。 [逐题排名与三轮耗时](paired-results.json) · [分组指标与增量](summary.json)

## 同场结果

| 240 题合并，230 题有标注 | Recall@5 | MRR@5 | Recall@10 | P95 |
| --- | ---: | ---: | ---: | ---: |
| 关键词 BM25 | 73.48% | 0.5856 | 80.87% | 35.05 ms |
| 原英文 BGE | **78.70%** | **0.6370** | **83.04%** | 97.63 ms |
| 中文 BGE | 35.65% | 0.2143 | 43.91% | 111.54 ms |
| BM25 + 中文 BGE RRF | 69.13% | 0.4982 | 79.57% | 143.10 ms |
| RRF + 词项重排 | 78.26% | 0.5899 | 82.17% | 145.14 ms |

| 108 道新题，104 题有标注 | Recall@5 | MRR@5 | Recall@10 | P95 |
| --- | ---: | ---: | ---: | ---: |
| 关键词 BM25 | 65.38% | 0.5072 | 75.96% | **38.22 ms** |
| 原英文 BGE | **75.00%** | **0.5907** | **79.81%** | 99.56 ms |
| 中文 BGE | 35.58% | 0.2014 | 43.27% | 112.46 ms |
| BM25 + 中文 BGE RRF | 61.54% | 0.4277 | 73.08% | 144.90 ms |
| RRF + 词项重排 | 71.15% | 0.4994 | 75.96% | 149.44 ms |

- **英文 BGE 对比关键词**　新独立集 Top-5 命中由 68/104 增至 78/104，增加 **9.62 个百分点**。MRR@5 增加 0.0835，Recall@10 增加 3.85 个百分点，P95 增加 61.35 ms。合并集 Recall@5 增加 5.22 个百分点。
- **中文 BGE 到混合重排**　新独立集 Recall@5 从 35.58% 经 RRF 的 61.54% 增至 71.15%。在相同 RRF 基线上启用词项重排，Recall@5 增加 **9.62 个百分点**，MRR@5 增加 0.0716，Recall@10 增加 2.88 个百分点，P95 增加 4.54 ms。
- **重排对比关键词**　新独立集的 Recall@5 增加 5.77 个百分点，Recall@10 相同，MRR@5 下降 0.0079，P95 从 38.22 ms 增至 149.44 ms。旧 106 题上重排的 Recall@5 为 86.27%，仍为该分组最高。旧 26 道独立题的结果也在汇总中。
- **双语拆分**　新增集的主文档均为英文资料。中文查询上英文 BGE 命中 29/52，关键词 17/52，中文 BGE 10/52，RRF 加重排 24/52。对应的英文查询分别命中 49/52、51/52、27/52、50/52。结果适用于本轮英文技术资料及冻结问法，独立人工相关性评审待开展。

## 简历表述

> 基于 533 篇公开技术文档与 13,648 个切片构建可复现检索基准，对比 240 道双语查询上的 BM25、双 BGE、RRF 和重排。108 道新独立查询中，英文 BGE 相对 BM25 的 Recall@5 从 65.38% 提升至 75.00%，MRR@5 从 0.507 提升至 0.591，P95 从 38.22 ms 增至 99.56 ms。

## 历史口径

原 106 道题由 53 个英文和中文题对组成，102 道有主相关文档，4 道无答案。第一次四组对照全部使用 **115 篇、4,955 个可引用切片**。相同题集上，关键词与中文混合重排的 Recall@5 分别为 89.2% 和 92.2%。同一时期 533 篇扩展结果只有关键词，Recall@5 为 81.4%。二者比较同时改变了语料范围，不能当作同场优化幅度。

第二轮在 **533 篇、13,648 个可引用切片**上补齐关键词、中文 BGE、RRF 与词项重排。同一 106 题的 Recall@5 分别为 81.4%、38.2%、77.5%、86.3%。中文 BGE 在 533 篇上使用 14,300 个 tokenizer 子切片，余弦分数门为 0.42。同期 26 道独立题上，关键词和混合重排均为 75.0%。历史数据及分母保持原样。 [可核查的历史口径](historical-audit.json) · [旧 106 道完整记录](../public_research_v2/retrieval-106.json) · [旧独立集](../public_research_v2/retrieval-holdout.json)

## 可复现步骤

本轮复用已存在的公开语料 SQLite、两套锁定模型缓存以及专用 PgVector。`RESEARCH_DATA_DIR` 指向语料 SQLite 的专项副本，`RESEARCH_POSTGRES_DSN` 指向项目专用数据库。历史中文向量集合可通过 `--legacy-zh-collection` 指定。以下命令在 Windows 仓库根目录运行，使用已有虚拟环境。

```powershell
$python = '.\.venv\Scripts\python.exe'
$bench = 'benchmarks/retrieval_resume_v1'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:OMP_NUM_THREADS = '2'
$env:MKL_NUM_THREADS = '2'
& $python -m scripts.verify_retrieval_holdout --database "$env:RESEARCH_DATA_DIR/tasks.sqlite3" --queries "$bench/new-holdout.tsv" --historical benchmarks/public_research_v1/retrieval-pairs.tsv benchmarks/public_research_v2/retrieval-holdout.tsv --output data/retrieval-label-audit.json
& $python -m scripts.benchmark_retrieval_models --prepare --output data/retrieval-index.json
& $python -m scripts.benchmark_retrieval_models --dataset historical_106=benchmarks/public_research_v1/retrieval-pairs.tsv --dataset previous_holdout_26=benchmarks/public_research_v2/retrieval-holdout.tsv --dataset "new_holdout=$bench/new-holdout.tsv" --output data/retrieval-results.json
```

新增题与源码在排名运行前由 `0fa791c` 冻结。没有使用 DeepSeek，也没有改动默认策略、服务代码或生产索引。两种向量的本地模型与 tokenizer 校验信息写在结果内。 [测量规则](protocol.md) · [108 道新增题](new-holdout.tsv) · [文档和行号核验](new-holdout-label-audit.json)

专项集合验证了 533 篇和 13,648 条规范切片，两种模型逐条对齐切片文本、文档 ID 与 URL。中文规范索引复用 12,998 条原向量，重算 650 条，耗时 55.8 秒。英文量化 ONNX BGE 从相同切片构建 13,648 条向量，耗时 1,294.5 秒。两套 tokenizer 分别有 2 个输入超过 512 Token，推理仍使用原模型的长度上限。测试机使用 AMD Ryzen 9 8945HX、Python 3.12.3，仅用本机 CPU。 [索引验收记录](index-acceptance.json)

PgVector 验收确认两个专项集合各有 13,648 条，原中文集合仍有 14,300 条，且锁定权重指纹一致。6 项检索和 PgVector 相关测试通过。所有汇总指标均用逐题排名与原始延迟重新核算。 [数据库验收](pgvector-acceptance.json)

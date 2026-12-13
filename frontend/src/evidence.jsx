import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import retail from '../../benchmarks/retail_final/summary.json'
import recovery from '../../benchmarks/retail_final/recovery.json'
import archiveReport from '../../benchmarks/retail_final/retail-live-report.md?raw'
import archiveChart from '../../benchmarks/retail_final/retail-live-chart.png'
import retrieval from '../../benchmarks/retrieval_resume_v1/summary.json'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

const pct = (value, digits = 2) => (100 * value).toFixed(digits) + '%'
const n = value => Number(value).toLocaleString('zh-CN')

export function Evidence({ sources, facts }) {
  if (!sources.length && !facts.length) return <p className="text-sm text-muted-foreground">暂无引用证据</p>
  return <>
    <h2>检索与引用</h2>
    {sources.map(source => <Card key={source.source_id} className="gap-2 py-3 shadow-none">
      <CardHeader><CardTitle className="text-sm">{source.source_id} · {source.title}</CardTitle></CardHeader>
      <CardContent className="space-y-2 text-sm"><p>{source.excerpt}</p><p className="text-xs text-muted-foreground">{source.query}</p>
        {/^https:\/\//.test(source.locator) && <a className="underline" href={source.locator} rel="noreferrer" target="_blank">查看原文</a>}
      </CardContent>
    </Card>)}
    {facts.length > 0 && <details><summary className="cursor-pointer font-medium">结构化事实（{facts.length}）</summary>
      <ul className="mt-2 space-y-2 text-sm">{facts.map((fact, index) => <li key={index}>
        {[fact.dimension, fact.entity, fact.statement, fact.source_id, fact.support_status].filter(Boolean).join(' · ')}
      </li>)}</ul></details>}
  </>
}

function Comparison({ columns, rows }) {
  return <div className="overflow-x-auto"><table className="w-full text-left text-sm">
    <thead className="bg-muted"><tr>{columns.map(column => <th className="px-3 py-2 font-medium" key={column}>{column}</th>)}</tr></thead>
    <tbody className="divide-y">{rows.map(row => <tr key={row[0]}>{row.map((value, index) =>
      <td className="px-3 py-2 tabular-nums" key={index}>{value}</td>)}</tr>)}</tbody>
  </table></div>
}

export function Benchmarks() {
  const { mcp, table, skills, scale, scale_repeat, regression } = retail
  const largest = scale.at(-1)
  const repeat = scale_repeat.at(-1)
  const direct = table.direct
  const sandbox = table.sandbox
  const preload = skills.preload
  const progressive = skills.progressive
  const labels = { keyword: 'BM25', bge_en: 'BGE English', bge_zh: 'BGE Chinese',
    rrf_zh: 'RRF 融合', rrf_zh_rerank: 'RRF + 重排' }
  return <div className="space-y-5">
    <div><h1 className="text-3xl font-semibold">实验评测</h1><p className="mt-2 text-sm text-muted-foreground">历史实验与归档证据 · 零售专项批次 2026-12-10</p></div>
    <section className="surface"><h2>跨系统经营分析</h2>
      <p className="text-sm">{n(largest.rows)} 条公开历史交易 · {mcp.tasks} 道经营与权限任务 · {mcp.response_models.join('、')}</p>
      <Comparison columns={['观测口径', '实验结果']} rows={[
        ['模型工具选择正确', `${mcp.selected_correct}／${mcp.tasks}`],
        ['实际发往 Java ERP 的 MCP 调用成功', `${mcp.executed.completed}／${mcp.required_calls}`],
        ['业务数值字段与独立 SQL 一致', `${mcp.business_numeric_ok}／${mcp.business_numeric_fields}`],
        ['运行时拦截的越权提议', mcp.categories.permission.total - mcp.permission_ok],
      ]} />
      <details><summary className="cursor-pointer text-sm font-medium">查看联合报告与原始图表</summary>
        <div className="document mt-3"><Markdown remarkPlugins={[remarkGfm]}>{archiveReport}</Markdown></div>
        <img className="mt-3 max-h-80 w-auto max-w-full border" src={archiveChart} alt="归档的零售对照统计图" />
      </details>
    </section>
    <section className="surface"><h2>Sandbox 表格分析</h2>
      <p className="text-sm">{direct.tasks} 道同源 CSV／Excel 配对题。数值准确率按字段计数，P95 为任务端到端耗时。</p>
      <Comparison columns={['指标', '直接模型计算', '注册 Docker 脚本']} rows={[
        ['数值准确率', pct(direct.fields_numeric_ok / direct.fields_numeric_total, 1), pct(sandbox.fields_numeric_ok / sandbox.fields_numeric_total, 1)],
        ['总 Token', n(direct.total_tokens), n(sandbox.total_tokens)],
        ['端到端 P95（秒）', direct.p95_s.toFixed(2), sandbox.p95_s.toFixed(2)],
      ]} />
      <p className="text-sm text-muted-foreground">总 Token 降低 {pct(1 - sandbox.total_tokens / direct.total_tokens, 1)}，端到端 P95 增加。</p>
    </section>
    <section className="surface"><h2>百万行分片批处理</h2>
      <p className="text-sm">{n(largest.rows)} 行分为 {largest.batch_summary.shard_count} 个分片，两个受限容器并行处理。单文件上限 20,000 行。</p>
      <Comparison columns={['指标', '第一轮', '第二轮']} rows={[
        ['总耗时（秒）', largest.batch_summary.wall_s.toFixed(2), repeat.batch_summary.wall_s.toFixed(2)],
        ['单容器内存峰值（MiB）', (largest.batch_summary.peak_container_bytes / 1048576).toFixed(1), (repeat.batch_summary.peak_container_bytes / 1048576).toFixed(1)],
        ['行数、净销量与净金额经独立 SQL 校验', largest.batch_summary.sql_exact ? '一致' : '未通过', repeat.batch_summary.sql_exact ? '一致' : '未通过'],
      ]} />
    </section>
    <section className="surface"><h2>Skill 渐进式加载</h2>
      <Comparison columns={['指标', '预加载', '渐进加载']} rows={[
        ['技能路由正确', `${preload.correct_routes}／${preload.rows}`, `${progressive.correct_routes}／${progressive.rows}`],
        ['完整任务成功', `${preload.complete}／${preload.rows}`, `${progressive.complete}／${progressive.rows}`],
        ['输入 Token', n(preload.input_tokens), n(progressive.input_tokens)], ['总 Token', n(preload.total_tokens), n(progressive.total_tokens)],
      ]} />
      <p className="text-sm text-muted-foreground">输入 Token 减少 {pct(1 - progressive.input_tokens / preload.input_tokens)}，总 Token 增加 {pct(progressive.total_tokens / preload.total_tokens - 1)}。工程价值体现于技能复用、按需加载和版本恢复。</p>
    </section>
    <section className="surface"><h2>检索与中断恢复</h2>
      <p className="text-sm">独立检索批次，{retrieval.index.snapshot.documents} 篇公开技术文档、{n(retrieval.index.snapshot.canonical_chunks)} 个切片。下表为新独立测试集。</p>
      <Comparison columns={['策略', 'Recall@5', 'MRR@5', 'P95（ms）']} rows={Object.entries(retrieval.groups).map(([key, group]) => {
        const row = group.new_holdout
        return [labels[key] || key, pct(row['recall@5']), row['mrr@5'].toFixed(3), row.p95_ms.toFixed(2)]
      })} />
      <p className="text-sm">零售专项归档回归 {regression.tests} 项，失败 {regression.failures} 项，错误 {regression.errors} 项。</p>
      <p className="text-sm text-muted-foreground">ERP 中断恢复前后外部调用记录 {recovery.mcp.before.external_calls.length} → {recovery.mcp.after.external_calls.length} 条。Sandbox 恢复后状态 {recovery.sandbox.after.status}。复现资料见仓库 <code>benchmarks/retail_final</code> 与 <code>benchmarks/retrieval_resume_v1</code>。</p>
    </section>
  </div>
}

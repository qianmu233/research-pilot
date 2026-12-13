import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { download, fetchResearch, research, uploadFile } from './api'

const labels = { trim: '去除文本首尾空格', deduplicate: '删除完全重复的行',
  null_invalid: '统一日期和数值格式，无效值置空', remove_empty: '移除全空行' }
const blank = Object.fromEntries(Object.keys(labels).map(key => [key, true]))

function Quality({ value }) {
  return <div className="space-y-2">
    <p className="text-sm">{value.rows} 行 · {value.column_count} 列 · {value.duplicates} 行完全重复</p>
    <div className="overflow-x-auto"><table className="min-w-full text-left text-sm">
      <thead><tr>{['字段', '类型', '空值', '唯一值', '格式异常', 'IQR 异常', '分布'].map(title =>
        <th key={title} scope="col" className="border-b px-2 py-2">{title}</th>)}</tr></thead>
      <tbody>{Object.entries(value.columns).map(([name, item]) => <tr key={name} className="border-b">
        <th scope="row" className="break-all p-2 font-medium">{name}{item.sensitive && ' · 已脱敏'}</th>
        <td className="p-2">{{ text: '文本', date: '日期', number: '数值' }[item.kind]}</td>
        <td className="p-2">{item.null} ({(100 * item.null_ratio).toFixed(1)}%)</td>
        <td className="p-2">{item.unique}</td><td className="p-2">{item.invalid_format}</td>
        <td className="p-2">{item.outliers}</td><td className="p-2">{item.distribution &&
          Object.entries(item.distribution).map(([key, value]) => <div key={key}>{key} {value}</div>)}</td>
      </tr>)}</tbody>
    </table></div>
  </div>
}

function DataDetails({ title, data }) {
  return <details className="rounded-lg border p-3"><summary className="cursor-pointer text-sm">{title}</summary>
    <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(data, null, 2)}</pre>
  </details>
}

export function AnalyticsCenter({ token, health, openTask, openSettings, initialSource, title = '智能数据分析' }) {
  const [dataset, setDataset] = useState(null)
  const [clean, setClean] = useState(null)
  const [rules, setRules] = useState(blank)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [source, setSource] = useState(initialSource || (health.sandbox_enabled ? 'file' : 'erp'))
  const [cleaned, setCleaned] = useState(true)
  async function run(action) {
    setError('')
    setBusy(true)
    try { await action() } catch (failure) { setError(failure.message) } finally { setBusy(false) }
  }
  async function upload(event) {
    const file = event.target.files?.[0]
    if (!file) return
    setClean(null)
    await run(async () => setDataset(await uploadFile('/api/analytics/uploads', token, file)))
  }
  function submit(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const file = cleaned && clean?.output ? clean.output.file_id : dataset?.file_id
    return run(async () => {
      const options = source === 'file' ? { analytics_file: file, analytics_model_plan: form.has('local-plan') } :
        { analytics_erp: true }
      const result = await research('/api/tasks', token, { mode: 'multi', model_ref:health.model_ref, provider: health.profiles?.[health.model_backend] ? health.model_backend : undefined, question: form.get('question'), options })
      await openTask(result.task_id)
    })
  }
  return <div className="space-y-5">
    <div className="page-heading"><div><h1>{title}</h1><p>检查数据质量、预览执行计划，并在确认后查询。</p></div></div>
    {!token && <div className="surface"><p>上传文件和 ERP 查询需要操作员令牌。</p>
      <Button variant="outline" onClick={openSettings}>配置操作员令牌</Button></div>}
    {error && <p role="alert" className="text-sm text-red-800">{error}</p>}
    <fieldset className="surface space-y-3" disabled={!token || busy}>
      <legend className="sr-only">数据源</legend>
      <h2>数据源</h2>
      <label className="block text-sm">选择分析数据源
        <select value={source} onChange={event => setSource(event.target.value)} className="ml-3 rounded-md border bg-white p-2">
          {health.sandbox_enabled && <option value="file">上传的 CSV 或 XLSX</option>}
          {health.erp_enabled && <option value="erp">ERP MCP 只读业务数据</option>}
        </select>
      </label>
      {source === 'file' ? <label className="block text-sm">上传 CSV 或 XLSX
        <input aria-label="上传 CSV 或 XLSX" className="ml-3 max-w-full" type="file" accept=".csv,.xlsx" onChange={upload} />
      </label> : <p className="text-sm text-muted-foreground">使用已授权的销售、商品排行和订单工具。请在问题中提供起止日期。</p>}
    </fieldset>
    {source === 'file' && dataset && <>
      <section className="surface space-y-3"><h2>数据质量 · {dataset.name}</h2><Quality value={dataset.quality} />
        <DataDetails title="原始数据样本（脱敏）" data={dataset.quality.sample} />
      </section>
      <section className="surface space-y-3"><h2>清洗计划</h2>
        {Object.entries(labels).map(([key, label]) => <label className="flex items-center gap-2 text-sm" key={key}>
          <input type="checkbox" checked={rules[key]} onChange={() => {
            setRules({ ...rules, [key]: !rules[key] })
            setClean(null)
          }} />{label}</label>)}
        <Button variant="outline" disabled={busy || !token} onClick={() => run(async () =>
          setClean(await research('/api/analytics/cleaning', token, { file_id: dataset.file_id, rules })))}>
          预览清洗
        </Button>
        {clean && <div className="space-y-3">
          <p className="text-sm">预计修改 {clean.audit.modified_rows} 行，删除 {clean.audit.deleted_rows} 行。</p>
          <Quality value={clean.after} />
          <DataDetails title="修改与删除记录样本（脱敏）" data={{ 修改前: clean.modified_before,
            修改后: clean.modified_after, 删除: clean.deleted, 字段修改计数: clean.audit.modified_by_column }} />
          {clean.status !== 'completed' ? <Button disabled={busy} onClick={() => run(async () =>
            setClean(await research('/api/analytics/cleaning/' + clean.id + '/confirm', token, { digest: clean.digest })))}>
            确认清洗并生成新文件
          </Button> : <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" disabled={busy} onClick={() => run(async () => {
              const result = await fetchResearch('/api/analytics/cleaning/' + clean.id + '/export', token)
              download(await result.blob(), 'cleaned-redacted.csv')
            })}>下载脱敏清洗结果</Button>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={cleaned}
              onChange={event => setCleaned(event.target.checked)} />使用清洗结果分析</label>
          </div>}
        </div>}
      </section>
    </>}
    <form className="surface space-y-3" onSubmit={submit}>
      <h2>SQL Copilot</h2>
      <label className="block text-sm" htmlFor="analytics-question">经营分析问题</label>
      <textarea id="analytics-question" name="question" required minLength={8} maxLength={2000}
        className="block min-h-24 w-full rounded-lg border bg-background p-3 text-sm"
        placeholder={source === 'file' ? '请分析月度销售额趋势和前10商品排行' : '请查询 2011-11-01 至 2011-12-01 的销售额和商品排行'} />
      {source === 'file' && health.model_backend === 'ollama' && <label className="flex gap-2 text-sm">
        <input type="checkbox" name="local-plan" />使用本地模型生成结构化分析意图</label>}
      <Button disabled={busy || !token || (source === 'file' && !dataset)}>生成分析计划</Button>
    </form>
  </div>
}

function Chart({ path, token, label }) {
  const [url, setUrl] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let current
    let live = true
    fetchResearch(path, token).then(response => response.blob()).then(blob => {
      if (live) { current = URL.createObjectURL(blob); setUrl(current) }
    }).catch(failure => { if (live) setError(failure.message) })
    return () => { live = false; if (current) URL.revokeObjectURL(current) }
  }, [path, token])
  return error ? <p role="alert">{error}</p> : url && <img className="max-w-full rounded-lg border" src={url} alt={label} />
}

export function AnalyticsReview({ task, token, mutate, onError }) {
  const plan = task.research?.analytics
  const [busy, setBusy] = useState(false)
  const [display, setDisplay] = useState('chart')
  if (!plan?.jobs) return null
  const path = '/api/tasks/' + task.id + '/analytics'
  async function confirm() {
    setBusy(true)
    onError('')
    try { await research(path + '/confirm', token, { digest: plan.digest }); mutate() }
    catch (failure) { onError(failure.message) }
    finally { setBusy(false) }
  }
  return <section className="surface space-y-4">
    <div className="section-top"><h2>{plan.source === 'file' ? 'SQL 与执行计划' : 'ERP 只读调用计划'}</h2>
      {plan.source === 'file' && plan.results && <div className="segmented" role="group" aria-label="结果视图">
        <button type="button" aria-pressed={display === 'chart'} onClick={() => setDisplay('chart')}>图表</button>
        <button type="button" aria-pressed={display === 'table'} onClick={() => setDisplay('table')}>表格</button>
      </div>}
    </div>
    {plan.jobs.map((job, index) => {
      const completed = plan.results?.[index + 1]
      const result = completed?.result
      return <div className="space-y-2 rounded-xl border p-3" key={index}>
        {job.query ? <>
          <pre className="overflow-x-auto whitespace-pre-wrap rounded-md bg-muted px-3 py-2 text-xs">{job.query.sql}</pre>
          <p className="text-sm">绑定参数 {JSON.stringify(job.query.params)}</p>
          <p className="text-sm">{job.plan.plan.join(' · ')}</p>
          {job.plan.notes.map(note => <p className="text-sm text-muted-foreground" key={note}>{note}</p>)}
          {job.query.rewrite_sql && <details><summary className="cursor-pointer text-sm">对照 SQL · 同口径重写</summary>
            <pre className="overflow-x-auto whitespace-pre-wrap rounded-md bg-muted px-3 py-2 text-xs">{job.query.rewrite_sql}</pre>
          </details>}
          {result && <div className="space-y-2">
            {display === 'table' && <div className="max-h-80 overflow-auto"><table className="platform-table">
                <thead><tr><th className="p-2">分组</th><th className="p-2">指标</th></tr></thead>
                <tbody>{result.rows.map(row => <tr className="border-t" key={row.bucket}>
                  <td className="p-2">{row.bucket}</td><td className="p-2">{row.metric ?? '无有效值'}</td>
                </tr>)}</tbody></table></div>}
            {result.optimization && <DataDetails title={'索引测试 · ' + result.median_ms + ' ms → ' +
              result.optimization.median_ms + ' ms'} data={result.optimization} />}
            {result.rewrite && <DataDetails title="SQL 重写计划及实测" data={result.rewrite} />}
            {result.growth && <DataDetails title="月度环比变化（%）" data={result.growth} />}
            {display === 'chart' && result.chart &&
              <Chart path={path + '/artifacts/' + (index + 1)} token={token} label={'查询图表 ' + (index + 1)} />}
          </div>}
        </> : <DataDetails title={job.name} data={completed ? { ...job.args, result: completed } : job.args} />}
        {completed && completed.status !== 'completed' && <p className="text-sm text-red-800">{completed.code}</p>}
      </div>
    })}
    {task.status === 'interrupted' && <Button disabled={busy} onClick={confirm}>确认执行已预览查询</Button>}
  </section>
}

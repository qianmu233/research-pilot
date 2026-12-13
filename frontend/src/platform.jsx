import { useEffect, useState } from 'react'
import { BrainCircuit, ChartNoAxesCombined, Cpu, Activity, ArrowDownRight, ArrowRight, BarChart3, Bell, BookOpen, Braces, ChevronRight,
  CircleHelp, ClipboardList, Database, Files, Layers3, LayoutDashboard, Menu, MessageSquare, Plus,
  Search, Send, Settings, Workflow, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { research, fetchResearch } from './api'

const name = '电商经营助手'
const items = [
  ['home', '工作台', LayoutDashboard, '工作空间'],
  ['chat', '智能对话', MessageSquare, '工作空间'],
  ['work', '深度调研', Workflow, '工作空间'],
  ['knowledge', '企业知识库', BookOpen, '工作空间'],
  ['analytics', '智能数据分析', BarChart3, '数据与协作', 'analytics_enabled'],
  ['sql', 'SQL Copilot', Database, '数据与协作', 'analytics_enabled'],
  ['memory', '长期记忆', Layers3, '数据与协作', 'memory_enabled'],
  ['cases', '综合验收', ClipboardList, '数据与协作', 'platform_enabled'],
  ['tasks', '任务中心', Files, '运营管理'],
  ['delivery', '飞书交付', Send, '运营管理', 'feishu_mode'],
  ['monitor', '运行监控', Activity, '运营管理'],
  ['experiences', '经验中心', BrainCircuit, '智能体优化', 'memory_enabled'],
  ['context', '上下文监控', ChartNoAxesCombined, '智能体优化'],
  ['cache', '缓存看板', Cpu, '智能体优化'],
  ['benchmarks', '实验评测', CircleHelp, '运营管理'],
  ['skills', '系统设置', Settings, '运营管理'],
]
const titles = Object.fromEntries(items.map(([key, label]) => [key, label]))
const statuses = { completed: '已完成', running: '执行中', pending: '待执行', failed: '失败', interrupted: '待恢复或审批',
  timed_out: '超时', cancelled: '已取消', unavailable: '不可访问', pending_approval: '待交付确认',
  failed_base: '登记失败', unknown_doc: '文档待核对', unknown_base: '登记待核对', base_pending: '待登记' }
const stageNames = { research: '背景调研与来源', file: '文件分析与 SQL', erp: 'ERP 经营核对' }
const kindNames = { research: '知识调研', file: '文件分析', erp: 'ERP 查询', case: '综合报告' }
const taskDate = value => value ? new Date(value).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
}) : '—'
const taskTokens = usage => usage?.total_tokens ??
  (usage?.input_tokens != null && usage?.output_tokens != null ? usage.input_tokens + usage.output_tokens : '—')

export function StateChip({ status }) {
  return <span className={'state-chip state-' + status}>{statuses[status] || status || '—'}</span>
}

export function PlatformShell({ choose, page, health, open, overview, selected, token, children }) {
  const [search, setSearch] = useState('')
  const [panel, setPanel] = useState(null)
  const [expanded, setExpanded] = useState(false)
  const alerts = (overview || []).filter(row => ['interrupted', 'failed', 'timed_out'].includes(row.status) ||
    row.delivery?.status === 'pending_approval')
  const found = search.trim() && (overview || []).filter(row => (row.question + row.id).toLowerCase()
    .includes(search.toLowerCase().trim())).slice(0, 7)
  const groups = Object.groupBy(items.filter(([, , , , flag]) => !flag || health?.[flag] && health[flag] !== 'off'),
    item => item[3])
  function goto(next, id) { setPanel(null); setExpanded(false); setSearch(''); open(next, id) }
  return <div className="enterprise-shell">
    <aside className={'enterprise-nav' + (expanded ? ' is-open' : '')}>
      <button className="brand" onClick={() => goto('home')}>
        <span className="brand-mark"><Workflow size={20} /></span><span>{name}</span>
      </button>
      <nav aria-label="产品导航">
        {Object.entries(groups).map(([group, links]) => <div className="nav-group" key={group}>
          <p>{group}</p>
          {links.map(([key, label, Icon]) => <button key={key} aria-current={page === key ? 'page' : undefined}
            onClick={() => goto(key)}><Icon size={17} />{label}</button>)}
        </div>)}
      </nav>
      <div className="nav-bottom"><span className="service-dot" data-ready={Boolean(health)} />{health ? '后端已连接' : '等待连接'}</div>
    </aside>
    <div className="enterprise-body">
      <header className="enterprise-header">
        <button className="icon-button enterprise-menu" type="button" aria-label="切换导航" onClick={() => setExpanded(!expanded)}><Menu size={19} /></button>
        <div className="breadcrumbs"><span>工作空间</span><ChevronRight size={14} /><strong>{selected ? '任务详情' : titles[page]}</strong></div>
        <div className="top-actions">
          <div className="global-search">
            <Search size={17} />
            <input aria-label="搜索当前可见任务" placeholder="搜索任务或 ID" value={search}
              onChange={event => { setSearch(event.target.value); setPanel('search') }}
              onFocus={() => search && setPanel('search')} onKeyDown={event => {
                if (event.key === 'Escape') setPanel(null)
                if (event.key === 'Enter' && found?.length) goto('work', found[0].id)
              }} />
            {search && <button aria-label="清除搜索" onClick={() => { setSearch(''); setPanel(null) }}><X size={14} /></button>}
            {panel === 'search' && search && <div className="top-panel">
              {found.length ? found.map(row => <button key={row.id} onClick={() => goto('work', row.id)}>
                <span>{row.question}</span><StateChip status={row.status} /></button>) :
                <p>当前可见任务没有匹配项。</p>}
            </div>}
          </div>
          {Object.keys(health?.profiles || {}).length > 1 ?
            <select className="model-pill provider-select" aria-label="新任务模型" title="只影响新建任务"
              value={health.model_backend} onChange={event => choose(event.target.value)}>
              {['deepseek', 'ollama', 'mock'].map(id => <option key={id} value={id} disabled={!health.profiles[id]}>
                {{deepseek:'DeepSeek Flash', ollama:'本地 Qwen', mock:'Mock · 模拟'}[id] || id}{!health.profiles[id] && '（不可用）'}
              </option>)}
            </select> : <span className="model-pill"><span className="service-dot" data-ready={Boolean(health)} />
            {health?.model_backend === 'mock' ? 'Mock 模型' : health?.model_backend === 'ollama' ? '本地 Qwen' :
              health?.model_name || health?.model_backend || '连接中'}</span>}
          <div className="notification-wrap">
            <button className="icon-button" aria-label="任务通知" aria-expanded={panel === 'alerts'}
              onClick={() => setPanel(panel === 'alerts' ? null : 'alerts')}><Bell size={19} />
              {alerts.length > 0 && <span className="alert-dot" />}</button>
            {panel === 'alerts' && <div className="top-panel">
              {alerts.length ? alerts.slice(0, 8).map(row => <button key={row.id} onClick={() => goto('work', row.id)}>
                <span>{row.question}</span><StateChip status={row.delivery?.status === 'pending_approval' ?
                  row.delivery.status : row.status} /></button>) : <p>当前没有待处理通知。</p>}
            </div>}
          </div>
          <button className="avatar-button" aria-label="技能与运行环境" title="系统设置" onClick={() => goto('skills')}>
            {token ? '管' : '访'}
          </button>
        </div>
      </header>
      <main className="enterprise-main">{children}</main>
    </div>
  </div>
}

export function PageHeading({ title, description, action }) {
  return <div className="page-heading"><div><h1>{title}</h1>{description && <p>{description}</p>}</div>{action}</div>
}

export function useLibrary(health, token) {
  const [value, setValue] = useState({})
  useEffect(() => {
    const abort = new AbortController()
    setValue({})
    async function fetchSection(key, endpoint, bearer) {
      try {
        const response = await fetchResearch(endpoint, bearer, { signal: abort.signal })
        const data = await response.json()
        if (!abort.signal.aborted) setValue(previous => ({ ...previous, [key]: data }))
      } catch (error) {
        if (!abort.signal.aborted) setValue(previous => ({ ...previous, [key + 'Error']: error.message }))
      }
    }
    if (health) {
      fetchSection('documents', '/api/documents?limit=200', token)
      if (health.corpus_enabled) fetchSection('corpus', '/api/corpus', token)
      if (health.memory_enabled && token) fetchSection('memories', '/api/memories?limit=1', token)
    }
    return () => abort.abort()
  }, [health, token])
  return value
}

export function Dashboard({ health, overview, library, open, children }) {
  const completed = overview?.filter(row => row.status === 'completed').length
  const pending = overview?.filter(row => ['pending', 'running', 'interrupted'].includes(row.status)).length
  const publications = overview?.filter(row => row.delivery?.status === 'completed').length
  const nav = [
    ['work', '深度调研', '拆分复杂任务，查看 Worker 与证据', Workflow],
    ['analytics', '智能数据分析', '审阅表格质量，验证趋势与排行', BarChart3, 'analytics_enabled'],
    ['knowledge', '企业知识库', '查看已索引文档与公开语料', BookOpen],
    ['cases', '综合验收', '关联调研、文件分析和 ERP 核对', ClipboardList, 'platform_enabled'],
  ]
  return <>
    <PageHeading title={health.account_mode?"运行概览":"工作台"} description={health.account_mode?"当前管理员工作区 · 最近 60 项可访问任务":"发起调研、分析数据，跟踪报告与协作交付。"}
      action={<Button onClick={() => open('work')}><Plus size={15} />新建研究</Button>} />
    <div className="overview-grid">
      {[['最近任务', overview?.length, ClipboardList], ['已完成任务', completed, Activity],
        ['执行中或待处理', pending, Workflow], ['完成交付', health?.feishu_mode && publications, Send]].map(([label, value, Icon]) =>
        <div className="metric-card" key={label}><div><span>{label}</span><Icon size={17} /></div>
          <strong>{value ?? '—'}</strong></div>)}
    </div>
    <div className="platform-columns">
      <div className="platform-stack">
        {!health.account_mode && <section className="editor-card"><header><div><h2>新建 AI 任务</h2>
          <p>选择执行模式、资料和技能。</p></div><span className="surface-icon"><Braces size={19} /></span></header>{children}</section>}
        <section className="surface"><div className="section-top"><h2>最近任务</h2>
          <button className="text-action" onClick={() => open('tasks')}>查看全部<ArrowRight size={15} /></button></div>
          <TaskRows rows={overview?.slice(0, health.account_mode?10:5)} open={open} compact />
        </section>
      </div>
      <aside className="platform-stack">
        <section className="surface quick-links"><h2>快捷入口</h2>
          {nav.filter(([, , , , flag]) => !flag || health?.[flag]).map(([key, title, hint, Icon]) =>
            <button key={key} onClick={() => open(key)}><span className="surface-icon"><Icon size={17} /></span>
              <span><strong>{title}</strong><small>{hint}</small></span><ChevronRight size={16} /></button>)}
        </section>
        <section className="surface"><h2>数据与记忆</h2>
          <dl className="side-stats">
            <div><dt>公开语料文档</dt><dd>{library.corpus?.documents ?? '—'}</dd></div>
            <div><dt>公开语料切片</dt><dd>{library.corpus?.chunks ?? '—'}</dd></div>
            <div><dt>已批准记忆</dt><dd>{library.memories?.counts?.approved ?? '—'}</dd></div>
            <div><dt>待审核记忆</dt><dd>{library.memories?.counts?.pending ?? '—'}</dd></div>
          </dl>
        </section>
      </aside>
    </div>
  </>
}

function TaskRows({ rows, open, compact, monitoring }) {
  if (!rows) return <p className="page-empty" role="status">正在读取任务…</p>
  if (!rows.length) return <p className="page-empty">当前没有符合条件的任务。</p>
  return <div className="table-scroll"><table className="platform-table">
    <thead><tr><th>任务</th><th>状态</th>{!compact && <th>来源</th>}
      {monitoring && <><th>模型调用 / Token</th><th>工具调用</th><th>模型累计耗时</th><th>当前阶段</th></>}
      <th>更新时间</th></tr></thead>
    <tbody>{rows.map(row => <tr key={row.id}><td><button className="task-link" onClick={() => open('work', row.id)}>
      {row.question}</button>{!compact && <small>{row.id}</small>}</td>
      <td><StateChip status={row.status} />{row.delivery && <div className="table-secondary"><StateChip status={row.delivery.status} /></div>}</td>
      {!compact && <td>{kindNames[row.kind] || '—'}</td>}
      {monitoring && <><td>{row.model_calls} / {taskTokens(row.usage)}<small>{row.model || row.provider || '—'}</small></td>
        <td>{row.tool_calls?.length ?? '—'}</td><td>{Math.round(row.duration_ms || 0)} ms</td>
        <td>{row.error_code || row.phase || '—'}</td></>}
      <td>{taskDate(row.updated_at)}</td></tr>)}</tbody>
  </table></div>
}

export function TaskCenter({ overview, open, view, refresh, liveMode }) {
  const [filter, setFilter] = useState('')
  const [query, setQuery] = useState('')
  const rows = overview?.filter(row => (view !== 'delivery' || row.delivery) &&
    (!filter || row.status === filter) && (row.question + row.id).toLowerCase().includes(query.toLowerCase()))
  return <><PageHeading title={view==="tasks" && liveMode==="off"?"我的任务":titles[view]} description={view === 'delivery' ?
    (liveMode === 'mock' ? '当前交付模式为本地模拟。' : '查看本实例中已准备或执行的飞书交付。') :
    '浏览本实例最近 60 项可访问任务，打开任务查看审批、轨迹、结果和恢复入口。'}
    action={<Button variant="outline" onClick={refresh}>刷新</Button>} />
    <section className="surface"><div className="filters">
      <label>筛选任务<input value={query} onChange={event => setQuery(event.target.value)} placeholder="任务名称或 ID" /></label>
      <label>状态<select value={filter} onChange={event => setFilter(event.target.value)}><option value="">全部</option>
        {Object.entries(statuses).slice(0, 7).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
    </div><TaskRows rows={rows} open={open} monitoring={view === 'monitor'} /></section>
  </>
}

export function Knowledge({ library, health, open }) {
  const [query, setQuery] = useState('')
  const docs = library.documents?.filter(row => row.title?.toLowerCase().includes(query.toLowerCase()))
  return <><PageHeading title="企业知识库" description="查看已接入资料和当前检索配置。"
    action={<Button variant="outline" onClick={() => open('work')}>从知识库发起调研<ArrowRight size={15} /></Button>} />
    <section className="surface"><div className="section-top"><h2>检索服务</h2><span className="state-chip">{health?.retrieval_backend || '—'}</span></div>
      <dl className="side-stats"><div><dt>公开文档</dt><dd>{library.corpus?.documents ?? '—'}</dd></div>
        <div><dt>可引用切片</dt><dd>{library.corpus?.chunks ?? '—'}</dd></div>
        <div><dt>Embedding</dt><dd>{health?.embedding_model || '—'}</dd></div></dl></section>
    <section className="surface"><div className="section-top"><h2>资料目录</h2>
      <input className="platform-input" aria-label="筛选资料" placeholder="搜索当前目录" value={query} onChange={event => setQuery(event.target.value)} /></div>
      {library.documentsError || library.corpusError ? <p role="alert">{library.documentsError || library.corpusError}</p> :
        docs ? <ul className="doc-list">{docs.map(row => <li key={row.document_id}><FileMark /><span>{row.title}</span></li>)}
          {!docs.length && <li>当前目录没有可显示的资料。</li>}</ul> : <p role="status">正在读取资料…</p>}</section>
  </>
}

const FileMark = () => <BookOpen size={16} />

export function CaseCenter({ token, overview, open, launch, initialId }) {
  const [cases, setCases] = useState([])
  const [id, setId] = useState(initialId || '')
  const [title, setTitle] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const current = cases.find(item => item.id === id)
  async function load() { setCases(await research('/api/platform/cases', token)) }
  useEffect(() => {
    if (token) load().catch(failure => setError(failure.message))
  }, [token])
  async function act(action) {
    setBusy(true); setError('')
    try { await action(); await load() } catch (failure) { setError(failure.message) } finally { setBusy(false) }
  }
  async function attach(event, stage) {
    const task_id = event.target.value
    if (!task_id) return
    await act(() => fetchResearch('/api/platform/cases/' + id + '/stages/' + stage, token, { method: 'PUT',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ task_id }) }))
  }
  return <><PageHeading title="综合验收" description="将独立审批的调研、文件分析和 ERP 核对组成同一份交付报告。"
    action={token && <Button variant="outline" onClick={() => act(async () => {})}>刷新阶段</Button>} />
    {!token ? <section className="surface"><p>综合验收需要操作员身份。</p>
      <Button variant="outline" onClick={() => open('skills')}>配置操作员令牌</Button></section> : <>
      {error && <p role="alert" className="text-sm text-red-800">{error}</p>}
      <section className="surface"><form className="filters" onSubmit={event => {
        event.preventDefault()
        act(async () => { const item = await research('/api/platform/cases', token, { title }); setId(item.id); setTitle('') })
      }}><label>案例名称<input value={title} onChange={event => setTitle(event.target.value)}
        placeholder="Online Retail II 零售经营分析与知识调研" minLength={8} maxLength={160} required /></label>
        <Button disabled={busy} type="submit"><Plus size={16} />创建案例</Button></form>
        {cases.length > 0 && <label className="field">打开已有案例<select value={id} onChange={event => setId(event.target.value)}>
          <option value="">选择案例</option>{cases.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select></label>}
      </section>
      {current && <section className="surface case-stages"><h2>{current.title}</h2>
        {Object.entries(stageNames).map(([stage, label]) => <div className="case-stage" key={stage}>
          <div><strong>{label}</strong><div className="mt-2">
            {current.stages[stage] ? <StateChip status={current.stages[stage].status} /> : <span className="muted-note">待关联</span>}
          </div></div>
          <div className="detail-actions">
            {current.stages[stage]?.task_id && <Button variant="outline" onClick={() => open('work', current.stages[stage].task_id)}>打开任务</Button>}
            {!current.report_task_id && <><select aria-label={'关联' + label} className="platform-input" defaultValue=""
              onChange={event => attach(event, stage)} disabled={busy}><option value="">关联已有任务</option>
              {overview?.filter(row => row.kind === stage).map(row => <option key={row.id} value={row.id}>{row.question.slice(0, 70)}</option>)}
            </select><Button variant="ghost" onClick={() => launch(id, stage)}><ArrowDownRight size={16} />发起阶段</Button></>}
          </div>
        </div>)}
        {current.report_task_id ? <Button onClick={() => open('work', current.report_task_id)}>打开综合报告</Button> :
          <Button disabled={busy || Object.keys(stageNames).some(stage => current.stages[stage]?.status !== 'completed')}
            onClick={() => act(async () => {
              const result = await research('/api/platform/cases/' + id + '/report', token, {})
              open('work', result.report_task_id)
            })}>生成综合报告</Button>}
      </section>}
    </>}
  </>
}

export function TaskContext({ task, open }) {
  const analytics = task.research?.analytics
  const evidenceCount = task.sources?.length || 0
  return <aside className="surface task-context"><h2>任务上下文</h2>
    <dl className="side-stats">
      <div><dt>任务 ID</dt><dd className="break-all font-mono text-xs">{task.id}</dd></div>
      <div><dt>引用来源</dt><dd>{evidenceCount} 条</dd></div>
      <div><dt>已召回记忆</dt><dd>{task.research?.memory?.recalled?.length ?? '—'}</dd></div>
      <div><dt>数据源</dt><dd>{analytics?.source === 'erp' ? 'ERP MCP' :
        analytics?.dataset?.name || (evidenceCount > 0 ? '调研证据' : '—')}</dd></div>
    </dl>
    {task.research?.platform_case && <div className="platform-stack">
      {Object.entries(task.research.platform_case.stages).map(([key, value]) =>
        <button className="text-action" key={key} onClick={() => open('work', value.task_id)}>{stageNames[key]}<ArrowRight size={15} /></button>)}
    </div>}
  </aside>
}

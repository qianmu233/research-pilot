import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ArrowUp, BarChart3, BookOpen, Braces, FileText, FlaskConical, History, Plus, ShieldCheck, Waypoints } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Sidebar, SidebarContent, SidebarGroup, SidebarGroupLabel, SidebarHeader, SidebarInset,
  SidebarMenu, SidebarMenuButton, SidebarMenuItem, SidebarProvider, SidebarTrigger } from '@/components/ui/sidebar'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { WorkspaceContainer } from '@/components/workspace/workspace-container'
import { TodoList } from '@/components/workspace/todo-list'
import { Evidence, Benchmarks } from './evidence'
import { download, fetchResearch, research, uploadFile } from './api'
import './style.css'

const skillsCN = { 'technology-research': '技术选型', 'academic-research': '学术文献',
  'business-analysis': '企业经营分析', 'data-analysis': '表格数据分析' }
const statuses = { pending: '待执行', running: '执行中', completed: '已完成', interrupted: '已中断',
  cancelled: '已取消', failed: '失败', timed_out: '超时', insufficient: '证据不足', denied: '已拦截', blocked: '已拦截' }
const phases = { complete: '已结束', interrupted: '等待恢复', supervisor: 'Supervisor 规划',
  sandbox_supervisor: '准备表格任务', sandbox_worker: '容器分析', sandbox_report: '汇总统计报告',
  mcp_supervisor: '选择 MCP 工具', mcp_worker: '调用 ERP', mcp_report: '汇总业务证据' }
const toolErrors = { MCP_INPUT_REJECTED: '工具或调用参数未通过运行时校验',
  MCP_PERMISSION_DENIED: '业务权限检查拒绝调用', MCP_PLANNING_FAILED: '模型工具规划失败',
  MCP_NO_TOOL_SELECTED: '没有可执行的工具调用' }
const pages = { work: ['调研工作台', Waypoints], skills: ['技能与运行环境', FlaskConical], benchmarks: ['实验评测', BarChart3] }
const active = new Set(['pending', 'running'])
const idPath = id => '/api/tasks/' + encodeURIComponent(id)
const fmt = value => value == null ? '—' : Number(value).toLocaleString('zh-CN')
const nameOfSkill = name => skillsCN[name] || name

function Notice({ error, children }) {
  return <p role={error ? 'alert' : 'status'} className={error ? 'text-sm text-red-800' : 'text-sm text-muted-foreground'}>{error || children}</p>
}
function Status({ status }) {
  const colors = { completed: 'bg-emerald-50 text-emerald-800', running: 'bg-blue-50 text-blue-800',
    failed: 'bg-red-50 text-red-800', interrupted: 'bg-amber-50 text-amber-900' }
  return <Badge variant="secondary" className={colors[status]}>{statuses[status] || status}</Badge>
}
function JsonDetails({ label, value }) {
  return <details className="rounded-lg border bg-white px-4 py-3"><summary className="cursor-pointer text-sm font-medium">{label}</summary>
    <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(value, null, 2)}</pre>
  </details>
}

function Composer({ health, skills, token, onCreated }) {
  const [selected, setSelected] = useState('')
  const [upload, setUpload] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [question, setQuestion] = useState('')
  const available = skills.filter(skill => skill.enabled && (skill.capability !== 'erp' || health?.erp_enabled)
    && (skill.capability !== 'sandbox' || health?.sandbox_enabled))
  const cloud = health?.model_backend === 'deepseek'
  async function submit(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    if (question.trim().length < 8) { setError('请至少输入 8 个字符'); return }
    setBusy(true)
    setError('')
    try {
      const strategy = form.get('mode')
      const mode = strategy === 'single' ? 'single' : 'multi'
      const options = { cloud_consent: form.has('cloud-consent') }
      if (selected) options.skill = selected
      if (selected === 'business-analysis') options.erp_with_documents = form.has('erp-documents')
      if (selected === 'data-analysis') {
        const file = form.get('table')
        if (!file?.size) throw new Error('请选择 CSV 或 Excel 文件')
        const metadata = await uploadFile('/api/sandbox/uploads', token, file)
        setUpload(metadata)
        options.analysis_file = metadata.file_id
        options.analysis_plan = Object.fromEntries(['period', 'value', 'group', 'date'].flatMap(field => {
          const value = form.get(field)?.trim()
          return value ? [[field, value]] : []
        }))
      }
      if (selected === 'academic-research' && form.get('paper')?.size) {
        const document = await uploadFile('/api/files', token, form.get('paper'))
        options.document_ids = [document.document_id]
      }
      if (strategy === 'controlled' || strategy === 'generic_fixed') options.strategy = strategy
      const task = await research('/api/tasks', token, { question: question.trim(), scope: form.get('scope').trim(), mode,
        ...(health?.workbench_mode || cloud || selected ? { options } : {}) })
      onCreated(task.task_id)
    } catch (failure) { setError(failure.message) }
    finally { setBusy(false) }
  }
  return <form onSubmit={submit} className="space-y-4 rounded-2xl border bg-background p-4 shadow-sm sm:p-5">
    <label className="block text-sm font-medium" htmlFor="question">研究问题</label>
    <textarea id="question" className="w-full resize-y rounded-xl border bg-muted/40 p-3 text-base outline-none focus-visible:ring-2 focus-visible:ring-ring"
      rows={4} required minLength={8} maxLength={2000} value={question} onChange={event => setQuestion(event.target.value)}
      placeholder="比较 PostgreSQL + pgvector 与独立向量数据库，考虑检索、运维和扩容成本。" />
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="field">执行模式<select name="mode" defaultValue="multi">
        <option value="single">单 Agent</option><option value="multi">多 Agent · Supervisor–Worker</option>
        {health?.workbench_mode && <><option value="controlled">多 Agent · 受控动态</option><option value="generic_fixed">多 Agent · 通用固定</option></>}
      </select></label>
      <label className="field">Agent Skill<select value={selected} onChange={event => setSelected(event.target.value)}>
        <option value="">自动选择</option>{available.map(item => <option key={item.name} value={item.name}>{nameOfSkill(item.name)} · v{item.version}</option>)}
      </select></label>
    </div>
    <label className="field">范围与约束<Input name="scope" maxLength={500} placeholder="可选，指定版本、地区或关注维度" /></label>
    {selected === 'academic-research' && <label className="field">文献附件<Input type="file" name="paper" accept=".pdf,.txt,.md" /></label>}
    {selected === 'business-analysis' && <label className="flex gap-2 text-sm"><input type="checkbox" name="erp-documents" />同时检索文档证据</label>}
    {selected === 'data-analysis' && <div className="space-y-3 rounded-xl border bg-muted/30 p-4">
      <label className="field">CSV 或 Excel<Input type="file" name="table" accept=".csv,.xlsx" required onChange={() => setUpload(null)} /></label>
      <p className="text-xs text-muted-foreground">单文件最多 20,000 行、6 MiB。注册脚本在隔离 Docker 容器执行。</p>
      {upload && <p className="text-sm">{upload.name} · {fmt(upload.size)} 字节 · {upload.format}</p>}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <label className="field">数值列<Input name="value" /></label><label className="field">分组列<Input name="group" /></label>
        <label className="field">日期列<Input name="date" /></label><label className="field">时间粒度<select name="period"><option value="month">月</option><option value="day">日</option></select></label>
      </div>
    </div>}
    {cloud && <label className="flex items-start gap-2 text-sm"><input type="checkbox" name="cloud-consent" />同意本任务按当前配置调用 DeepSeek</label>}
    <div className="flex flex-wrap items-center justify-between gap-3">
      {error ? <Notice error={error} /> : <span className="text-sm text-muted-foreground">{health?.model_name || health?.model_backend || '等待后端连接'}</span>}
      <Button disabled={busy || !health}><ArrowUp />{busy ? '提交中…' : '开始研究'}</Button>
    </div>
  </form>
}

function Environments({ health, skills, token, setToken }) {
  const [tools, setTools] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function discover() {
    setBusy(true)
    setError('')
    setTools(null)
    try { setTools(await research('/api/erp/tools?refresh=true', token)) }
    catch (failure) { setError(failure.message) }
    finally { setBusy(false) }
  }
  return <div className="space-y-5">
    <section className="surface"><h2>运行配置</h2>
      <dl className="grid grid-cols-2 gap-4 text-sm lg:grid-cols-4">
        {Object.entries({ 模型: health?.model_backend, 检索: health?.retrieval_backend,
          ERP: health && (health.erp_enabled ? '已启用' : '未启用'), Sandbox: health && (health.sandbox_enabled ? '已启用' : '未启用') })
          .map(([label, value]) => <div key={label}><dt className="text-muted-foreground">{label}</dt><dd>{value || '不可用'}</dd></div>)}
      </dl>
      <label className="field max-w-lg">操作员令牌<Input type="password" value={token} onChange={event => { setToken(event.target.value); setTools(null) }} autoComplete="off" /></label>
      <p className="text-sm text-muted-foreground">输入当前实例的操作员令牌后，可以读取已授权的 ERP 工具和表格任务。令牌仅保存在当前页面内存。</p>
    </section>
    <section className="surface"><h2>技能目录</h2>
      {!skills.length && <Notice>当前实例未返回技能</Notice>}
      {skills.map(skill => <article className="flex items-start justify-between gap-4 border-t pt-3" key={skill.name}>
        <div><p className="font-medium">{nameOfSkill(skill.name)}</p><p className="mt-1 text-sm text-muted-foreground">{skill.description}</p></div>
        <Badge variant="outline">{skill.version ? 'v' + skill.version : '未登记版本'}</Badge></article>)}
    </section>
    <section className="surface"><h2>MCP 工具</h2>
      <div><Button variant="outline" disabled={!health?.erp_enabled || busy} onClick={discover}>{busy ? '发现中…' : '检查服务并发现工具'}</Button></div>
      {error && <Notice error={error} />}
      {tools && <><Notice>MCP 已连接 · 协议 {tools.protocol}</Notice>{tools.tools.map(tool =>
        <JsonDetails key={tool.name} label={tool.name + ' · ' + (tool.description || '参数定义')} value={tool.inputSchema || tool} />)}</>}
    </section>
    {health?.sandbox_enabled && <section className="surface"><h2>Sandbox 执行边界</h2>
      <p className="text-sm">注册脚本 <code>/opt/analyze.py</code>。容器隔离网络、使用只读根文件系统和非特权账户，运行内存限制为 256 MiB。</p>
      <p className="text-sm text-muted-foreground">单文件最多 20,000 行。执行阶段、容器回收和统计结果从当前任务记录读取。</p>
    </section>}
  </div>
}

function Artifacts({ task, token, onError }) {
  const sandbox = task.research?.sandbox
  const [image, setImage] = useState(null)
  const hasChart = sandbox?.files?.includes('chart.png')
  useEffect(() => {
    if (!hasChart) return
    const controller = new AbortController()
    let url
    fetchResearch(idPath(task.id) + '/artifacts/chart.png', token, { signal: controller.signal })
      .then(response => response.blob()).then(blob => {
        if (controller.signal.aborted) return
        url = URL.createObjectURL(blob)
        setImage({ id: task.id, url })
      }).catch(error => { if (!controller.signal.aborted) onError(error.message) })
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url) }
  }, [task.id, token, hasChart, onError])
  async function save(name) {
    try {
      const response = await fetchResearch(idPath(task.id) + '/artifacts/' + encodeURIComponent(name), token)
      download(await response.blob(), name)
    } catch (failure) { onError(failure.message) }
  }
  if (!sandbox) return <Notice>当前任务尚无 Sandbox 产物</Notice>
  return <section className="space-y-4">
    <p className="text-sm">注册脚本 /opt/analyze.py · {sandbox.status} · {sandbox.elapsed_ms ?? '—'} ms
      {sandbox.container_removed === true && ' · 容器已回收'}{sandbox.code && ' · ' + sandbox.code}</p>
    {image?.id === task.id && <img src={image.url} alt="本次分析生成的统计图" className="max-h-[36rem] w-auto max-w-full rounded-xl border bg-white" />}
    <div className="flex flex-wrap gap-2">{sandbox.files?.map(name => <Button key={name} variant="outline" onClick={() => save(name)}><FileText />下载 {name}</Button>)}</div>
    {sandbox.statistics && <JsonDetails label="统计结果与数据规模" value={sandbox.statistics} />}
  </section>
}

function Task({ task, token, mutate, onError }) {
  const [busy, setBusy] = useState(false)
  const data = task.research || {}
  const workers = task.progress?.subtasks || []
  const skill = data.skill
  const budget = task.budget || {}
  const usage = task.usage || {}
  const todos = workers.map(worker => ({ content: worker.objective,
    status: ({ running: 'in_progress', failed: 'blocked', timed_out: 'blocked' })[worker.status] || worker.status }))
  async function action(kind) {
    setBusy(true)
    onError('')
    try {
      if (kind === 'report') {
        const report = await research(idPath(task.id) + '/report', token)
        download(new Blob([report.markdown], { type: 'text/markdown;charset=utf-8' }), 'research-' + task.id + '.md')
      } else {
        await research(idPath(task.id) + '/' + kind, token, {})
        mutate()
      }
    } catch (failure) { onError(failure.message) }
    finally { setBusy(false) }
  }
  return <div className="space-y-5">
    <div className="flex flex-wrap items-center gap-2"><Status status={task.status} /><Badge variant="outline">{task.mode === 'multi' ? '多 Agent' : '单 Agent'}</Badge>
      {skill?.name && <Badge variant="outline">{nameOfSkill(skill.name)} · v{skill.version}</Badge>}
      <span className="text-sm text-muted-foreground">{phases[task.phase] || task.phase}</span></div>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h1 className="max-w-4xl text-2xl font-semibold leading-snug">{task.question}</h1>
      <div className="flex flex-wrap gap-2">
        {['failed', 'interrupted', 'timed_out'].includes(task.status) && <Button variant="outline" disabled={busy} onClick={() => action('resume')}>恢复执行</Button>}
        {(active.has(task.status) || task.status === 'interrupted') && <Button variant="outline" disabled={busy} onClick={() => action('cancel')}>取消任务</Button>}
        {task.status === 'completed' && <Button variant="outline" disabled={busy} onClick={() => action('report')}><FileText />导出报告</Button>}
      </div>
    </div>
    {task.error_code && <Notice error={task.error_code} />}
    <dl className="grid grid-cols-2 gap-3 rounded-xl border bg-muted/25 p-4 text-sm sm:grid-cols-4">
      {Object.entries({ 模型调用: fmt(task.model_calls) + ' 次', 剩余预算: fmt(budget.remaining_model_calls) + ' 次',
        '输入／输出 Token': fmt(usage.input_tokens) + ' / ' + fmt(usage.output_tokens), 工具调用: fmt(task.external_calls?.length) + ' 次' })
        .map(([label, value]) => <div key={label}><dt className="text-xs text-muted-foreground">{label}</dt><dd className="mt-1 font-medium tabular-nums">{value}</dd></div>)}
    </dl>
    <Tabs defaultValue="report">
      <TabsList className="flex h-auto flex-wrap justify-start"><TabsTrigger value="report">报告</TabsTrigger>
        <TabsTrigger value="execution">执行过程</TabsTrigger><TabsTrigger value="evidence">引用证据</TabsTrigger>
        <TabsTrigger value="calls">工具调用</TabsTrigger><TabsTrigger value="artifacts">文件产物</TabsTrigger></TabsList>
      <TabsContent value="report" className="surface mt-3">
        {task.report ? <div className="document"><Markdown remarkPlugins={[remarkGfm]}>{task.report}</Markdown></div> :
          <Notice>{active.has(task.status) ? '报告生成后会在此显示' : '当前任务暂无可预览报告'}</Notice>}
      </TabsContent>
      <TabsContent value="execution" className="surface mt-3">
        <h2>Supervisor 与 Worker</h2>
        {todos.length > 0 && <TodoList todos={todos} className="translate-y-0 rounded-xl border-b" />}
        {task.progress && <Notice>已完成 {task.progress.completed_subtask_count}／{task.progress.subtask_count} 个子任务</Notice>}
        {workers.map(worker => <details key={worker.subtask_id} className="rounded-lg border p-3">
          <summary className="cursor-pointer text-sm">{worker.objective} · {statuses[worker.status] || worker.status} · {worker.retrieval_rounds} 轮
            {worker.started_at && worker.completed_at && ' · ' + ((Date.parse(worker.completed_at) - Date.parse(worker.started_at)) / 1000).toFixed(2) + ' 秒'}</summary>
          <div className="mt-3 space-y-3"><p className="text-sm">{worker.scope}</p>
            <JsonDetails label="检索查询、结构化事实和执行尝试" value={{ rounds: worker.rounds, facts: worker.facts, failures: worker.failures, attempts: worker.total_attempts }} /></div>
        </details>)}
        {skill && <JsonDetails label="技能路由、加载记录与版本" value={skill} />}
        <JsonDetails label="流程事件、模型耗时和恢复记录" value={{ trace: task.trace, model: task.model_events, errors: task.tool_errors }} />
        {data.grounding && <JsonDetails label="Validator 引用校验" value={data.grounding} />}
      </TabsContent>
      <TabsContent value="evidence" className="surface mt-3"><Evidence sources={task.sources || []} facts={data.facts || []} /></TabsContent>
      <TabsContent value="calls" className="surface mt-3">
        {!task.external_calls?.length && <Notice>当前任务尚无外部调用记录</Notice>}
        {(task.tool_errors || []).map((code, index) => <Notice key={index} error={toolErrors[code] || code} />)}
        {(task.external_calls || []).map((event, index) => <JsonDetails key={index} label={[event.kind, event.name, statuses[event.status] || event.status].filter(Boolean).join(' · ')} value={event} />)}
        {data.business_evidence?.map(item => <JsonDetails key={item.id} label={item.tool + ' · ' + (item.request_id || item.id)} value={item} />)}
      </TabsContent>
      <TabsContent value="artifacts" className="surface mt-3"><Artifacts task={task} token={token} onError={onError} /></TabsContent>
    </Tabs>
  </div>
}

function App() {
  const [page, setPage] = useState('work')
  const [id, setId] = useState(null)
  const [health, setHealth] = useState(null)
  const [token, setToken] = useState('')
  const [skills, setSkills] = useState([])
  const [history, setHistory] = useState([])
  const [record, setRecord] = useState(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const auth = token.trim()
  useEffect(() => {
    let live = true
    Promise.all([research('/health'), research('/api/skills')]).then(([info, catalog]) => {
      if (live) { setHealth(info); setSkills(catalog.skills) }
    }).catch(failure => { if (live) setError(failure.message) })
    return () => { live = false }
  }, [refresh])
  useEffect(() => {
    let live = true
    const timer = setTimeout(() => research('/api/tasks', auth).then(rows => {
      if (live) setHistory(rows)
    }).catch(failure => { if (live) setError(failure.message) }), 250)
    return () => { live = false; clearTimeout(timer) }
  }, [auth, id, record?.status, refresh])
  useEffect(() => {
    if (!id) return
    let live = true
    let timer
    async function poll() {
      try {
        const task = await research(idPath(id), auth)
        if (!live) return
        setRecord({ task, auth })
        if (active.has(task.status)) timer = setTimeout(poll, 1100)
      } catch (failure) { if (live) { setRecord(null); setError(failure.message) } }
    }
    poll()
    return () => { live = false; clearTimeout(timer) }
  }, [id, auth, refresh])
  function show(next, selected = null) { setPage(next); setId(selected); setError('') }
  const task = record?.task?.id === id && record.auth === auth ? record.task : null
  return <SidebarProvider className="h-svh min-h-0">
    <Sidebar collapsible="icon">
      <SidebarHeader className="px-3 py-4"><div className="flex items-center gap-3 px-1">
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary text-primary-foreground"><Waypoints size={18} /></span>
        <div className="group-data-[collapsible=icon]:hidden"><p className="font-semibold tracking-tight">ResearchPilot</p><p className="text-xs text-muted-foreground">自主调研与分析</p></div>
      </div></SidebarHeader>
      <SidebarContent>
        <SidebarGroup><SidebarMenu>
          <SidebarMenuItem><SidebarMenuButton onClick={() => show('work')} tooltip="新建研究"><Plus /><span>新建研究</span></SidebarMenuButton></SidebarMenuItem>
          {Object.entries(pages).map(([key, [label, Icon]]) => <SidebarMenuItem key={key}>
            <SidebarMenuButton tooltip={label} isActive={page === key && !id} onClick={() => show(key)}><Icon /><span>{label}</span></SidebarMenuButton>
          </SidebarMenuItem>)}
        </SidebarMenu></SidebarGroup>
        <SidebarGroup><SidebarGroupLabel><History className="mr-2 size-3.5" />历史任务</SidebarGroupLabel><SidebarMenu>
          {history.map(item => <SidebarMenuItem key={item.id}><SidebarMenuButton isActive={id === item.id} tooltip={item.question}
            onClick={() => show('work', item.id)}><span>{item.question}</span></SidebarMenuButton></SidebarMenuItem>)}
          {!history.length && <p className="px-2 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden">暂无任务</p>}
        </SidebarMenu></SidebarGroup>
      </SidebarContent>
    </Sidebar>
    <SidebarInset className="min-w-0">
      <WorkspaceContainer className="h-svh">
        <header className="flex h-15 shrink-0 items-center gap-3 border-b px-4 sm:px-6"><SidebarTrigger />
          <span className="text-sm font-medium">{pages[page][0]}</span>
          <Badge className="ml-auto" variant="outline"><ShieldCheck size={13} />{health?.model_backend === 'mock' ? 'Mock 模型' : health?.model_backend || '待连接'}</Badge>
        </header>
        <main className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto max-w-6xl space-y-5 px-4 py-8 sm:px-8">
            {error && <Notice error={error} />}
            {page === 'work' && (id ? task ? <Task key={id} task={task} token={auth} mutate={() => setRefresh(value => value + 1)} onError={setError} />
              : !error && <Notice>正在读取任务…</Notice> :
              <div className="mx-auto max-w-3xl space-y-6 pt-4 lg:pt-14"><div>
                <div className="mb-4 grid size-10 place-items-center rounded-xl border bg-muted"><BookOpen size={20} /></div>
                <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">新建研究任务</h1>
                <p className="mt-3 text-sm text-muted-foreground">定义研究范围，查看 Agent 执行过程，审阅带证据的报告。</p>
              </div><Composer health={health} skills={skills} token={auth} onCreated={selected => show('work', selected)} />
              {(health?.erp_enabled || health?.sandbox_enabled) && <Button variant="ghost" onClick={() => show('skills')}><Braces />运行环境与操作员令牌</Button>}
              </div>)}
            {page === 'skills' && <><h1 className="text-3xl font-semibold">技能与运行环境</h1><Environments health={health} skills={skills} token={token} setToken={setToken} /></>}
            {page === 'benchmarks' && <Benchmarks />}
          </div>
        </main>
      </WorkspaceContainer>
    </SidebarInset>
  </SidebarProvider>
}

createRoot(document.getElementById('root')).render(<App />)

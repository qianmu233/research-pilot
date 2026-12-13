import {FeishuLaunch} from "./feishu-launch"
import {ChatPage} from './chat'
import { ModelsPage,useModels } from './models'
import {RetailPage, RetailResults} from './retail'
import { SESSION } from './api'
import { useEffect, useState, useMemo } from 'react'
import { createRoot } from 'react-dom/client'
import { ArrowUp, FileText } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { TodoList } from '@/components/workspace/todo-list'
import { Evidence, Benchmarks } from './evidence'
import { FeishuDelivery, FeishuOptions, useFeishu } from './feishu'
import { Optimization } from './optimization'
import { MemoryCenter, TaskMemory } from './memory'
import { AnalyticsCenter, AnalyticsReview } from './analytics'
import { CaseCenter, Dashboard, Knowledge, PageHeading, PlatformShell, TaskCenter, TaskContext, useLibrary } from './platform'
import { download, fetchResearch, research, uploadFile } from './api'
import './style.css'
import { Entry, Shell, UsersPage, PasswordPage, Personal, LibraryView } from './product'
import { Paperclip, SlidersHorizontal, Sparkles, Layers, Telescope, ChartColumn, BookOpen } from 'lucide-react'

const skillsCN = { 'technology-research': '技术选型', 'academic-research': '学术文献',
  'business-analysis': '企业经营分析', 'data-analysis': '表格数据分析' }
const statuses = { pending: '待执行', running: '执行中', completed: '已完成', interrupted: '已中断',
  cancelled: '已取消', failed: '失败', timed_out: '超时', insufficient: '证据不足', denied: '已拦截', blocked: '已拦截' }
const phases = { complete: '已结束', interrupted: '等待恢复', supervisor: 'Supervisor 规划',
  analytics_approval: '等待审批查询', analytics_supervisor: '规划数据分析', analytics_workers: 'Worker 并行分析',
  sandbox_supervisor: '准备表格任务', sandbox_worker: '容器分析', sandbox_report: '汇总统计报告',
  mcp_supervisor: '选择 MCP 工具', mcp_worker: '调用 ERP', mcp_report: '汇总业务证据' }
const toolErrors = { MCP_INPUT_REJECTED: '工具或调用参数未通过运行时校验',
  MCP_PERMISSION_DENIED: '业务权限检查拒绝调用', MCP_PLANNING_FAILED: '模型工具规划失败',
  MCP_NO_TOOL_SELECTED: '没有可执行的工具调用' }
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

function Composer({ simple, source, open, health, skills, token, onCreated, defaultMode = 'multi' }) {
  const [optionsOpen, expand] = useState(false)
  const [attachment, attach] = useState(null)
  const [selected, setSelected] = useState('')
  const [upload, setUpload] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [question, setQuestion] = useState('')
  const available = skills.filter(skill => skill.enabled && (skill.capability !== 'erp' || health?.erp_enabled)
    && (skill.capability !== 'sandbox' || health?.sandbox_enabled))
  const cloud = ['deepseek','openai'].includes(health?.model_backend)
  const feishu = useFeishu(health?.feishu_mode, token)
  async function submit(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    if (health?.account_mode && !health.profiles[health.model_backend]) {setError('请重新选择可用模型');return}
    if (question.trim().length < 8) { setError('请至少输入 8 个字符'); return }
    setBusy(true)
    setError('')
    try {
      const strategy = form.get('mode')
      const mode = strategy === 'single' ? 'single' : 'multi'
      const options = { cloud_consent: form.has('cloud-consent') }
      if (form.has('memory')) {
        options.memory = true
        options.memory_cloud_consent = form.has('memory-cloud-consent')
      }
      if (source) options.document_ids = [source.document_id]
      if (attachment) {
        const document = await uploadFile('/api/files', token, attachment)
        options.document_ids = [...(options.document_ids || []),document.document_id]
      }
      const sources = form.getAll('feishu-source')
      if (sources.length > 4) throw new Error('最多选择四份飞书资料')
      if (sources.length) {
        if (cloud && !form.has('feishu-cloud-consent')) throw new Error('需要确认飞书资料的云端使用范围')
        const snapshots = await Promise.all(sources.map(alias => research('/api/feishu/snapshots', token, { alias })))
        options.feishu_snapshots = snapshots.map(item => item.id)
        options.feishu_cloud_consent = form.has('feishu-cloud-consent')
      }
      if (form.has('feishu-agent')) options.feishu_agent = true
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
      if (!simple && selected === 'academic-research' && form.get('paper')?.size) {
        const document = await uploadFile('/api/files', token, form.get('paper'))
        options.document_ids = [document.document_id]
      }
      if (strategy === 'controlled' || strategy === 'generic_fixed') options.strategy = strategy
      const task = await research('/api/tasks', token, { question: question.trim(), scope: form.get('scope').trim(), mode, model_ref:health?.model_ref, provider: health?.profiles?.[health.model_backend] ? health.model_backend : undefined,
        ...(health?.workbench_mode || cloud || selected ? { options } : {}) })
      await onCreated(task.task_id)
    } catch (failure) { setError(failure.message) }
    finally { setBusy(false) }
  }
  const deep = defaultMode !== 'single'
  if (simple) return <div className="landing">
    <div className="intro"><span className="emblem">{deep?<Telescope/>:<Layers/>}</span>
      <h1>{deep?'想深入研究什么？':'今天，我能帮你做什么？'}</h1>
      {deep && <p>拆解问题，汇总多方证据，生成附带引用的调研报告。</p>}</div>
    <form className="bubble" onSubmit={submit}>
      {source && <p className="filetag"><BookOpen size={16}/>{source.title}</p>}
      {attachment && <button className="filetag" type="button" onClick={()=>attach(null)}>{attachment.name} ×</button>}
      <textarea required minLength={8} maxLength={2000} aria-label="输入问题" placeholder={deep?'描述你的研究目标和关注维度…':'输入问题，或添加文档作为参考…'}
        value={question} onChange={e=>setQuestion(e.target.value)} onKeyDown={e=>{
          if(e.key==='Enter' && !e.shiftKey && !e.nativeEvent.isComposing){e.preventDefault();if(!busy)e.currentTarget.form.requestSubmit()}
        }}/>
      <input type="hidden" name="mode" value={defaultMode}/>
      <div className="bar"><label title="添加 PDF、TXT 或 Markdown"><Paperclip size={19}/><span>附件</span>
        <input type="file" aria-label="添加文档" className="sr-only" accept=".pdf,.txt,.md" onChange={e=>{attach(e.target.files[0]);e.target.value=''}}/></label>
        <button type="button" aria-expanded={optionsOpen} onClick={()=>expand(!optionsOpen)}><SlidersHorizontal size={17}/>任务选项</button>
        <button aria-label="发送" className="send" disabled={busy || !health?.profiles?.[health?.model_backend] || question.trim().length<8}><ArrowUp size={20}/></button>
      </div>
      <div className="options" hidden={!optionsOpen}>
        <label className="field">范围与约束<Input name="scope" maxLength={500} placeholder="可选，限定版本、时间或研究范围"/></label>
        <label className="field">分析方式<select value={selected} onChange={e=>setSelected(e.target.value)}>
          <option value="">自动选择</option>{available.filter(s=>s.capability!=='sandbox').map(s=><option key={s.name} value={s.name}>{nameOfSkill(s.name)}</option>)}</select></label>
        {selected==='business-analysis' && <label><input type="checkbox" name="erp-documents"/> 同时检索文档</label>}
        {health.memory_enabled && <label><input type="checkbox" name="memory"/> 使用个人记忆并提取待审核候选</label>}
        {health.memory_enabled && cloud && <label><input type="checkbox" name="memory-cloud-consent"/> 允许本次云端规划使用个人记忆</label>}
        <FeishuOptions mode={health.feishu_mode} connection={feishu} cloud={cloud}/>
      </div>
      {cloud && <label className="consent"><input type="checkbox" required name="cloud-consent"/> 同意本次将问题及选用资料发送至 {health.model_name}</label>}
      {error && <Notice error={error}/>}
      {busy && <Notice>正在提交任务…</Notice>}
    </form>
    <div className="shortcuts">
      <button onClick={()=>open(deep?'chat':'work')}>{deep?<Sparkles/>:<Telescope/>}{deep?'智能对话':'深度调研'}</button>
      {health.analytics_enabled && <button onClick={()=>open('analytics')}><ChartColumn/>分析表格</button>}
      <button onClick={()=>open('knowledge')}><BookOpen/>选择资料</button>
    </div>
    <small>至少输入 8 个字符 · Enter 发送 · Shift + Enter 换行</small>
  </div>
  return <form onSubmit={submit} className="space-y-4 rounded-2xl border bg-background p-4 shadow-sm sm:p-5">
    <label className="block text-sm font-medium" htmlFor="question">研究问题</label>
    <textarea id="question" className="w-full resize-y rounded-xl border bg-muted/40 p-3 text-base outline-none focus-visible:ring-2 focus-visible:ring-ring"
      rows={4} required minLength={8} maxLength={2000} value={question} onChange={event => setQuestion(event.target.value)}
      placeholder="比较 PostgreSQL + pgvector 与独立向量数据库，考虑检索、运维和扩容成本。" />
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="field">执行模式<select name="mode" defaultValue={defaultMode}>
        <option value="single">单 Agent</option><option value="multi">多 Agent · Supervisor–Worker</option>
        {health?.controlled_research && <><option value="controlled">多 Agent · 受控动态</option><option value="generic_fixed">多 Agent · 通用固定</option></>}
      </select></label>
      <label className="field">Agent Skill<select value={selected} onChange={event => setSelected(event.target.value)}>
        <option value="">自动选择</option>{health?.skills_enabled && <option value="default">默认调研流程</option>}
        {available.map(item => <option key={item.name} value={item.name}>{nameOfSkill(item.name)} · v{item.version}</option>)}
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
    {cloud && <label className="flex items-start gap-2 text-sm"><input type="checkbox" name="cloud-consent" />同意本任务按当前配置调用 {health.model_name}</label>}
    {health?.memory_enabled && token && selected !== 'data-analysis' && <fieldset className="space-y-2 rounded-xl border p-3">
      <legend className="px-1 text-sm">长期记忆</legend>
      <label className="flex items-start gap-2 text-sm"><input type="checkbox" name="memory" defaultChecked />召回历史记忆，并在完成后提取待审核候选</label>
      {cloud && <label className="flex items-start gap-2 text-sm"><input type="checkbox" name="memory-cloud-consent" />同意本次云端 规划使用我有权访问的私有记忆</label>}
    </fieldset>}
    {selected !== 'data-analysis' && <FeishuOptions mode={health?.feishu_mode} connection={feishu} cloud={cloud} />}
    <div className="flex flex-wrap items-center justify-between gap-3">
      {error ? <Notice error={error} /> : <span className="text-sm text-muted-foreground">{health?.model_name || health?.model_backend || '等待后端连接'}</span>}
      <Button disabled={busy || !health}><ArrowUp />{busy ? '提交中…' : '开始研究'}</Button>
    </div>
  </form>
}

function Environments({ section, health, skills, token, setToken }) {
  const feishu = useFeishu(health?.feishu_mode, token.trim())
  const [tools, setTools] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function remember(logout) {
    setBusy(true)
    setError('')
    try {
      await fetchResearch('/api/session', token.trim(), {method: logout ? 'DELETE' : 'POST'})
      if (logout && health.account_mode) return location.reload()
      setToken(logout ? '' : SESSION)
      setTools(null)
    } catch (failure) { setError(failure.message) }
    finally { setBusy(false) }
  }
  async function discover() {
    setBusy(true)
    setError('')
    setTools(null)
    try { setTools(await research('/api/erp/tools?refresh=true', token)) }
    catch (failure) { setError(failure.message) }
    finally { setBusy(false) }
  }
  return <div className="space-y-5">
    {section!=='tools' && <section className="surface"><h2>运行配置</h2>
      <dl className="grid grid-cols-2 gap-4 text-sm lg:grid-cols-4">
        {Object.entries({ 模型: health?.model_backend, 检索: health?.retrieval_backend,
          ERP: health && (health.erp_enabled ? '已启用' : '未启用'), Sandbox: health && (health.sandbox_enabled ? '已启用' : '未启用') })
          .map(([label, value]) => <div key={label}><dt className="text-muted-foreground">{label}</dt><dd>{value || '不可用'}</dd></div>)}
      </dl>
      {token === SESSION ? <div className="flex items-center gap-3">
        <span>已验证本机操作员 · 最长 7 天</span>
        <Button variant="outline" disabled={busy} onClick={() => remember(true)}>退出登录</Button>
      </div> : <>
        <label className="field max-w-lg">操作员令牌<Input type="password" value={token} onChange={event => { setToken(event.target.value); setTools(null) }} autoComplete="off" /></label>
        {health?.platform_enabled && <Button variant="outline" disabled={busy || !token.trim()} onClick={() => remember(false)}>在此浏览器记住登录 7 天</Button>}
        <p className="text-sm text-muted-foreground">仅在可信个人设备上记住登录。未选择时令牌仅在当前页面有效。</p>
      </>}
      {health?.feishu_mode !== 'off' && health?.feishu_mode && <p role="status" className="text-sm">
        飞书 · {health.feishu_mode === 'mock' ? '本地模拟' : '真实 CLI'} · {
          feishu?.available ? '可用' : (feishu?.error || '等待令牌校验')}</p>}
    </section>}
    {(section!=='skills' || !health.account_mode) && <>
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
    </>}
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

function Task({ simple, task, token, mutate, onError, feishuMode, memoryEnabled }) {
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
      {(data.quality === 'partial' || data.platform_case?.quality === 'partial') && <Badge className="bg-amber-50 text-amber-900" variant="secondary">报告部分完成</Badge>}
      {skill?.name && <Badge variant="outline">{nameOfSkill(skill.name)} · v{skill.version}</Badge>}
      <span className="text-sm text-muted-foreground">{phases[task.phase] || (simple ? '' : task.phase)}</span></div>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h1 className={simple?"question-line":"max-w-4xl text-2xl font-semibold leading-snug"}>{task.question}</h1>
      <div className="flex flex-wrap gap-2">
        {['failed', 'interrupted', 'timed_out'].includes(task.status) && task.phase !== 'analytics_approval' &&
          <Button variant="outline" disabled={busy} onClick={() => action('resume')}>恢复执行</Button>}
        {(active.has(task.status) || task.status === 'interrupted') && <Button variant="outline" disabled={busy} onClick={() => action('cancel')}>取消任务</Button>}
        {task.status === 'completed' && <Button variant="outline" disabled={busy} onClick={() => action('report')}><FileText />导出报告</Button>}
      </div>
    </div>
    {task.error_code && <Notice error={task.error_code} />}
    {!simple && <dl className="grid grid-cols-2 gap-3 rounded-xl border bg-muted/25 p-4 text-sm sm:grid-cols-4">
      {Object.entries({ 模型调用: fmt(task.model_calls) + ' 次', 剩余预算: fmt(budget.remaining_model_calls) + ' 次',
        '输入／输出 Token': fmt(usage.input_tokens) + ' / ' + fmt(usage.output_tokens), 工具调用: fmt(task.external_calls?.length) + ' 次' })
        .map(([label, value]) => <div key={label}><dt className="text-xs text-muted-foreground">{label}</dt><dd className="mt-1 font-medium tabular-nums">{value}</dd></div>)}
    </dl>}
    {task.research?.model?.provider && <p className="text-sm text-muted-foreground">{simple?(task.research.model.model||task.research.model.provider):'本任务绑定模型 · '+(task.research.model.model || task.research.model.provider)}</p>}
    <AnalyticsReview task={task} token={token} mutate={mutate} onError={onError} />
    <Tabs defaultValue="report">
      <TabsList className="flex h-auto flex-wrap justify-start"><TabsTrigger value="report">报告</TabsTrigger>
        <TabsTrigger value="execution">执行过程</TabsTrigger><TabsTrigger value="evidence">引用证据</TabsTrigger>
        {memoryEnabled && task.options?.memory && <TabsTrigger value="memory">历史记忆</TabsTrigger>}
        {!simple && <TabsTrigger value="calls">工具调用</TabsTrigger>}<TabsTrigger value="artifacts">文件产物</TabsTrigger></TabsList>
      <TabsContent value="report" className="surface mt-3">
        {task.report ? <div className="document"><Markdown remarkPlugins={[remarkGfm]}>{task.report}</Markdown></div> :
          <Notice>{active.has(task.status) ? '报告生成后会在此显示' : '当前任务暂无可预览报告'}</Notice>}
        {task.research?.retail_results && <section aria-label="经营图表" className="mt-6">
          <h2>经营图表</h2><RetailResults results={task.research.retail_results}/>
        </section>}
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
      {memoryEnabled && task.options?.memory && <TabsContent value="memory" className="surface mt-3"><TaskMemory task={task} token={token} /></TabsContent>}
      <TabsContent value="calls" className="surface mt-3">
        {!task.external_calls?.length && <Notice>当前任务尚无外部调用记录</Notice>}
        {(task.tool_errors || []).map((code, index) => <Notice key={index} error={toolErrors[code] || code} />)}
        {(task.external_calls || []).map((event, index) => <JsonDetails key={index} label={[event.kind, event.name, statuses[event.status] || event.status].filter(Boolean).join(' · ')} value={event} />)}
        {data.business_evidence?.map(item => <JsonDetails key={item.id} label={item.tool + ' · ' + (item.request_id || item.id)} value={item} />)}
      </TabsContent>
      <TabsContent value="artifacts" className="surface mt-3"><Artifacts task={task} token={token} onError={onError} /></TabsContent>
    </Tabs>
    {feishuMode!=='off' && <FeishuDelivery task={task} mode={feishuMode} token={token} />}
  </div>
}

function urlTask() {
  const task = new URLSearchParams(location.search).get('task')
  return /^[a-f0-9]{32}$/.test(task || '') ? task : null
}

function urlChat() {
  const id = new URLSearchParams(location.search).get('chat')
  return /^[a-f0-9]{32}$/.test(id || '') ? id : null
}

function chatOpen() {
  return urlChat() || new URLSearchParams(location.search).get('view') === 'chat'
}

function App({health: initial, account}) {
  const [admin, consoleMode] = useState(false)
  const simple = !!account && !admin
  const [source, pick] = useState(null)
  const [epoch, reset] = useState(0)
  const landing = account&&initial?.retail_enabled?'retail-home':account?'chat':'home'
  const [page, setPage] = useState(()=>urlTask()?'work':account&&chatOpen()?'chat':landing)
  const [id, setId] = useState(urlTask)
  const [chatId,setChatId] = useState(urlChat)
  const [chatRevision,reviseChat] = useState(0)
  const [server] = useState(()=>{
    if(!account || account.owner) return initial
    const profiles={...initial.profiles}
    if(account.role!=='ADMIN') delete profiles.mock
    return {...initial, profiles, feishu_mode:'off',erp_enabled:false}
  })
  const key = account?'rp.model.'+account.id:'rp.model'
  const [preference, prefer] = useState(() => localStorage.getItem(key))
  function choose(provider) {
    localStorage.setItem(key, provider)
    prefer(provider)
  }
  const catalog=useModels(server,account)
  const selectedModel=catalog?.selected
  const unavailable = catalog ? !!catalog.data&&!selectedModel?.available : preference && !Object.hasOwn(server?.profiles || {}, preference)
  const provider = unavailable && !account ? server?.preferred : preference || server?.preferred
  const health = useMemo(() => server?.model_registry ? {...server,
    profiles:selectedModel?.available?{[selectedModel.provider]:selectedModel.name}:{},
    model_backend:selectedModel?.provider,model_name:selectedModel?.name,model_ref:selectedModel?.ref,
    controlled_research:selectedModel?.provider!=='mock'&&server.controlled_research
  } : server && provider ? {...server, model_backend: provider, model_name: server.profiles[provider],
    controlled_research: provider !== 'mock' && server.controlled_research} : server, [server, provider,selectedModel?.name,selectedModel?.ref,selectedModel?.available])
  const [token, setToken] = useState(account?SESSION:'')
  const [skills, setSkills] = useState([])
  const [overview, setOverview] = useState(null)
  const [record, setRecord] = useState(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [caseLaunch, setCaseLaunch] = useState(null)
  const [lastCase, setLastCase] = useState(null)
  const auth = token.trim()
  const library = useLibrary(health, auth)
  const update = () => setRefresh(value => value + 1)
  useEffect(() => {
    let live = true
    const expired = () => { if(account)return location.reload(); setToken(''); setRecord(null); setError('登录已失效，请在系统设置中重新验证') }
    window.addEventListener('rp-session-expired', expired)
    Promise.all([research('/api/skills',account?SESSION:''), account?null:research('/api/session').catch(() => null)]).then(([catalog, session]) => {
      if (live && session?.active) setToken(current => current || SESSION)
      if (live) { setSkills(catalog.skills) }
    }).catch(failure => { if (live) setError(failure.message) })
    return () => { live = false; window.removeEventListener('rp-session-expired', expired) }
  }, [])
  useEffect(() => {
    let live = true
    let timer
    setOverview(null)
    async function load() {
      try {
        const response = await research('/api/platform/overview', auth)
        if (!live) return
        setOverview(response.items)
        if (response.items.some(item => active.has(item.status))) timer = setTimeout(load, 4000)
      } catch (failure) { if (live) setError(failure.message) }
    }
    load()
    return () => { live = false; clearTimeout(timer) }
  }, [auth, id, record?.task?.status, refresh])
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
  function show(next, selected = null, syncUrl = true) {
    reset(x=>x+1); pick(null); setPage(next); setId(next==='work'?selected:null)
    setChatId(next==='chat'?selected:null); setError(''); setCaseLaunch(null)
    if (!syncUrl) return
    const url = new URL(location.href)
    if (next === 'work' && selected) url.searchParams.set('task', selected)
    else url.searchParams.delete('task')
    if (next === 'chat' && account) {
      url.searchParams.set('view','chat')
      if(selected)url.searchParams.set('chat',selected)
      else url.searchParams.delete('chat')
    } else {
      url.searchParams.delete('view');url.searchParams.delete('chat')
    }
    if (url.href !== location.href) history.pushState(null, '', url)
  }
  function openConversation(selected) {
    setChatId(selected)
    const url=new URL(location.href)
    url.searchParams.set('view','chat')
    url.searchParams.set('chat',selected)
    history.replaceState(null,'',url)
  }
  useEffect(() => {
    const restore = () => {
      const task = urlTask()
      if(task)show('work',task,false)
      else if(account&&chatOpen())show('chat',urlChat(),false)
      else show(landing,null,false)
    }
    window.addEventListener('popstate', restore)
    return () => window.removeEventListener('popstate', restore)
  }, [landing])
  function launch(caseId, stage) {
    show(stage === 'research' ? 'work' : stage === 'erp' ? 'sql' : 'analytics')
    setCaseLaunch({ caseId, stage })
    setLastCase(caseId)
  }
  async function openCreated(selected) {
    if (caseLaunch) {
      await fetchResearch('/api/platform/cases/' + caseLaunch.caseId + '/stages/' + caseLaunch.stage, auth,
        { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ task_id: selected }) })
    }
    show('work', selected)
  }
  const task = record?.task?.id === id && record.auth === auth ? record.task : null
  const composer = (defaultMode) => <Composer key={epoch} simple={simple} open={show} source={source} health={health} skills={skills} token={auth}
    onCreated={openCreated} defaultMode={defaultMode} />
  const Frame = account?Shell:PlatformShell
  return <Frame catalog={catalog} account={account} admin={admin} switchView={consoleMode} choose={choose} page={page} health={health} open={show}
    selected={id} chatId={chatId} chatRevision={chatRevision} overview={overview} token={auth}>
    <div className="enterprise-content">
      {account && unavailable && <Notice error="模型不可用，请在模型管理中启动 Ollama 或选择已安装的模型。"/>}
      {error && <Notice error={error} />}
      {health?.platform_enabled && !auth && page !== 'skills' && <p className="surface mb-4">访客模式 · 历史任务、记忆与交付记录按权限隐藏。<button className="text-action" onClick={() => show('skills')}>验证操作员身份</button></p>}
      {caseLaunch && <div className="case-banner"><span>正在为综合验收创建阶段任务</span>
        <Button variant="ghost" onClick={() => show('cases')}>返回综合验收</Button></div>}
      {admin && page==='users' && <UsersPage account={account}/>}
      {page.startsWith('retail-') && <RetailPage key={page} page={page} token={auth} health={health} open={show}/>}
      {page==='models' && catalog && <ModelsPage catalog={catalog} />}
      {page==='password' && <PasswordPage account={account}/>}
      {page==='personal' && <Personal account={account}>{health.memory_enabled && <MemoryCenter token={auth} openTask={selected=>show('work',selected)}/>}</Personal>}
      {page === 'home' && <Dashboard health={health} overview={overview} library={library} open={show}>{composer('multi')}</Dashboard>}
      {page === 'work' && id && (task ? <div className={simple?"reading":"task-layout"}><div className="min-w-0"><Task simple={simple} key={id} task={task} token={auth}
        feishuMode={health?.feishu_mode} memoryEnabled={health?.memory_enabled} mutate={update} onError={setError} /></div>
        {!simple && <TaskContext task={task} open={show} />}</div> : !error && <Notice>正在读取任务…</Notice>)}
      {page === 'chat' && account && <ChatPage key={epoch} id={chatId} token={auth} health={health} opened={openConversation}
        revision={()=>reviseChat(n=>n+1)} overview={overview} open={show} onTask={update}/>}
      {page === 'chat' && !account && <section className="surface"><h1>智能对话</h1>
        <p>使用支持账号登录的本地工作台查看个人聊天历史。</p>
        <Button variant="outline" onClick={()=>show('work')}>打开深度调研</Button></section>}
      {page === 'work' && !id && <div className={simple?"":"compose-page"}>
        {!simple && <PageHeading title="深度调研" description="选择资料，查看 Planner、Worker、引用与最终报告。" />}
        {composer('multi')}</div>}
      {page==='knowledge' && simple && <LibraryView library={library} select={doc=>{show('work');pick(doc)}}/>}
      {page === 'knowledge' && !simple && <Knowledge library={library} health={health} open={show} />}
      {['skills','tools'].includes(page) && <><PageHeading title={page==='tools'?'MCP 与 Skills':'系统设置'} description="技能、服务连接与本地操作员身份。" />
        <Environments section={page} health={health} skills={skills} token={token} setToken={setToken} /></>}
      {page === 'benchmarks' && <Benchmarks />}
      {['analytics', 'sql'].includes(page) && !(account && unavailable) && health?.analytics_enabled && <AnalyticsCenter key={page + auth}
        token={auth} health={health} openTask={openCreated} title={page === 'sql' ? 'SQL Copilot' : '智能数据分析'}
        initialSource={caseLaunch?.stage === 'erp' && health.erp_enabled ? 'erp' : undefined} openSettings={() => show('skills')} />}
      {['experiences', 'context', 'cache'].includes(page) && <Optimization key={page + auth} page={page} token={auth} overview={overview} open={show} />}
      {page === 'memory' && health?.memory_enabled && <MemoryCenter token={auth} openTask={selected => show('work', selected)} />}
      {page === 'cases' && health?.platform_enabled && <CaseCenter key={auth} token={auth} overview={overview}
        open={show} launch={launch} initialId={lastCase} />}
      {['tasks', 'delivery', 'monitor'].includes(page) && <TaskCenter key={page} overview={overview}
        open={show} view={page} refresh={update} liveMode={health?.feishu_mode} />}
    </div>
  </Frame>
}

createRoot(document.getElementById('root')).render(location.pathname==='/auth/feishu/launch'
  ? <FeishuLaunch/> : <Entry>{state=><App {...state}/>}</Entry>)

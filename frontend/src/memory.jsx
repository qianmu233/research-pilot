import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { fetchResearch, research } from './api'

const states = { pending: '待审核', approved: '已保存', archived: '已归档', rejected: '已拒绝' }
const types = { episodic: '情景记忆', semantic: '语义记忆' }
const explain = {
  MEMORY_AUTH_REQUIRED: '当前令牌尚未获得记忆权限。', MEMORY_SOURCE_UNAVAILABLE: '当前无法确认来源访问权限。',
  MEMORY_CONFLICT_REQUIRES_REVIEW: '检测到冲突，请核对旧版本并明确选择要取代的记忆。',
  MEMORY_VISIBILITY_DENIED: '项目共享仅允许可追溯的公开资料。', MEMORY_DUPLICATE: '已存在相同或高度相似的记忆。',
  MEMORY_SOURCE_TASK_UNAVAILABLE: '来源任务尚未完成或不在当前账号的权限内。',
}

function Reference({ value }) {
  const link = /^https:\/\//i.test(value.locator)
  return <li className="break-words">
    {link ? <a className="underline" href={value.locator} target="_blank" rel="noreferrer">{value.title}</a> : value.title}
    {value.version && ` · 版本 ${value.version}`}<p className="text-muted-foreground">{value.locator}</p>
    <p>{value.quote}</p>
  </li>
}

function MemoryCard({ item, own, change, openTask }) {
  const [editing, setEditing] = useState(false)
  const [replacing, setReplacing] = useState('')
  const [visibility, setVisibility] = useState(item.visibility_scope)
  const active = ['approved', 'pending'].includes(item.status)
  const shared = item.evidence_refs.every(ref => ref.public)
  return <article className="rounded-xl border p-4 space-y-3">
    <div className="flex flex-wrap justify-between gap-2"><h3 className="font-semibold">{item.title}</h3>
      <span className="text-sm text-muted-foreground">{types[item.memory_type]} · {states[item.status]} · {item.visibility_scope === 'project' ? '项目' : '个人'}</span></div>
    <p className="text-sm whitespace-pre-wrap">{item.content}</p>
    <p className="text-xs text-muted-foreground">置信度 {item.confidence.toFixed(2)} · {item.created_at.slice(0, 10)} · {item.valid_until ? `有效至 ${item.valid_until.slice(0, 10)}` : '未指定有效期'} · 已使用 {item.usage_count} 次</p>
    <details className="text-sm"><summary>来源与版本</summary><div className="space-y-2 pt-2">
      <p className="break-all">来源任务 {item.source_task_id}{own && <Button variant="ghost" onClick={() => openTask(item.source_task_id)}>查看报告</Button>}</p>
      {item.supersedes_id && <p>替代版本 {item.supersedes_id}</p>}
      <ul className="space-y-2">{item.evidence_refs.map((value, index) => <Reference key={index} value={value} />)}</ul>
    </div></details>
    {own && item.status === 'pending' && <div className="flex flex-wrap items-end gap-2">
      <label className="field">可见范围<select value={visibility} onChange={event => setVisibility(event.target.value)}>
        <option value="user">个人</option>{shared && <option value="project">项目</option>}
      </select></label>
      {!!item.conflict_ids.length && <label className="field">存在冲突，选择取代版本<select value={replacing} onChange={event => setReplacing(event.target.value)}>
        <option value="">选择已核对的版本</option>{item.conflict_ids.map(id => <option key={id}>{id}</option>)}
      </select></label>}
      <Button disabled={!!item.conflict_ids.length && !replacing} onClick={() => change(item, { action: 'approve', visibility_scope: visibility, ...(replacing ? { supersedes_id: replacing } : {}) })}>批准</Button>
      <Button variant="outline" onClick={() => change(item, { action: 'reject' })}>拒绝</Button>
    </div>}
    {own && <div className="flex flex-wrap gap-2">
      {active && <><Button variant="outline" onClick={() => setEditing(value => !value)}>编辑</Button>
        <Button variant="outline" onClick={() => change(item, { action: 'archive' })}>归档</Button></>}
      <Button variant="ghost" onClick={() => window.confirm('永久删除该记忆和对应索引？') && change(item, null)}>删除</Button>
    </div>}
    {editing && <form className="grid gap-2 border-t pt-3" onSubmit={async event => {
      event.preventDefault()
      const form = new FormData(event.currentTarget)
      const expires = form.get('expires')
      const saved = await change(item, { action: 'edit', title: form.get('title'), content: form.get('content'),
        ...(expires ? { valid_until: new Date(expires).toISOString() } : {}) })
      if (saved) setEditing(false)
    }}>
      <label className="field">标题<Input required name="title" maxLength={160} defaultValue={item.title} /></label>
      <label className="field">内容<textarea className="rounded-md border p-2" required name="content" minLength={12} maxLength={640} defaultValue={item.content} /></label>
      <label className="field">新有效期（可选）<Input name="expires" type="datetime-local" /></label>
      <Button>保存为待审核版本</Button>
    </form>}
  </article>
}

export function MemoryCenter({ token, openTask }) {
  const [filter, setFilter] = useState({ status: 'pending', kind: '', q: '' })
  const [revision, setRevision] = useState(0)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    setData(null)
    if (!token) return
    const search = new URLSearchParams(Object.entries(filter).filter(([, value]) => value))
    research('/api/memories?' + search, token).then(result => { if (current) setData(result) })
      .catch(failure => { if (current) setError(explain[failure.message] || failure.message) })
    return () => { current = false }
  }, [token, filter, revision])
  async function change(item, body) {
    setError('')
    try {
      await fetchResearch('/api/memories/' + item.memory_id, token, { method: body ? 'PATCH' : 'DELETE',
        ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}) })
      setRevision(value => value + 1)
      return true
    } catch (failure) { setError(explain[failure.message] || failure.message); return false }
  }
  return <section className="surface space-y-4">
    <h1 className="text-3xl font-semibold">记忆中心</h1>
    <p className="text-sm text-muted-foreground">管理跨任务可复用的知识。每条候选记忆须经批准后才会被召回。</p>
    {!token && <p>请在「技能与运行环境」输入操作员令牌。</p>}
    {error && <p role="alert" className="text-sm text-red-800">{error}</p>}
    {data && <dl className="grid grid-cols-3 gap-3 rounded-xl bg-muted/30 p-4">{['approved', 'pending', 'archived'].map(key =>
      <div key={key}><dt className="text-sm">{states[key]}</dt><dd className="text-xl">{data.counts[key]}</dd></div>)}</dl>}
    {token && <form className="grid gap-2 sm:grid-cols-[1fr_1fr_2fr_auto]" onSubmit={event => {
      event.preventDefault(); setError(''); setFilter(Object.fromEntries(new FormData(event.currentTarget)))
    }}>
      <label className="field">状态<select name="status" defaultValue={filter.status}><option value="">全部</option>
        {Object.entries(states).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="field">类型<select name="kind" defaultValue={filter.kind}><option value="">全部</option>
        {Object.entries(types).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="field">搜索<Input name="q" maxLength={200} placeholder="搜索标题或内容" /></label>
      <Button className="self-end">筛选</Button>
    </form>}
    {data?.items.map(item => <MemoryCard key={`${item.memory_id}:${item.updated_at}`} item={item}
      own={data.user_id === item.user_id} change={change} openTask={openTask} />)}
    {data?.items.length === 0 && <p className="text-sm text-muted-foreground">当前筛选下没有记忆。</p>}
  </section>
}

export function TaskMemory({ task, token }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    research(`/api/tasks/${task.id}/memory`, token).then(result => { if (current) setData(result) })
      .catch(failure => { if (current) setError(explain[failure.message] || failure.message) })
    return () => { current = false }
  }, [task.id, task.status, token])
  return <div className="space-y-3"><h2>本次召回的历史记忆</h2>
    {error && <p role="alert">{error}</p>}
    {data && <><p className="text-sm text-muted-foreground">上下文保守预算 {data.token_upper_bound} Token。历史记忆用于规划。</p>
      {data.items.length === 0 && <p className="text-sm">没有可显示的已批准记忆。</p>}
      {data.items.map(item => <details key={item.memory_id} className="rounded-lg border p-3 text-sm">
        <summary>{item.title} · {item.used ? '规划采用' : '已召回'}</summary>
        <p>{item.content}</p><p className="break-all">原任务 {item.source_task_id}</p>
        <ul>{item.evidence_refs.map((value, index) => <Reference key={index} value={value} />)}</ul>
      </details>)}</>}
  </div>
}

import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { research } from './api'

export function useFeishu(mode, token) {
  const [connection, setConnection] = useState(null)
  useEffect(() => {
    setConnection(null)
    if (!mode || mode === 'off' || !token) return
    let live = true
    research('/api/feishu', token).then(value => { if (live) setConnection(value) })
      .catch(error => { if (live) setConnection({ mode, available: false, error: error.message }) })
    return () => { live = false }
  }, [mode, token])
  return connection
}

export function FeishuOptions({ mode, connection, cloud }) {
  if (!mode || mode === 'off') return null
  const simulation = mode === 'mock'
  return <fieldset className="space-y-3 rounded-xl border bg-muted/30 p-4">
    <legend className="px-1 text-sm font-medium">飞书资料与交付</legend>
    <p className="text-sm" role="status">{connection?.available
      ? (simulation ? '本地模拟 · 不连接飞书' : 'CLI 凭据就绪 · 资源访问将在调用时校验')
      : connection?.error || '等待操作者令牌'}</p>
    {connection?.available && <>
      {connection.sources.length > 0 && <div className="space-y-2">
        <p className="text-sm font-medium">可选文档</p>
        {connection.sources.map(alias => <label key={alias} className="flex gap-2 text-sm">
          <input type="checkbox" name="feishu-source" value={alias} />{alias}</label>)}
        {cloud && <label className="flex gap-2 text-sm"><input type="checkbox" name="feishu-cloud-consent" />
          同意将选中的飞书资料用于本任务的 DeepSeek 调研</label>}
      </div>}
      <label className="flex gap-2 text-sm"><input type="checkbox" name="feishu-agent" />
        让 Agent 根据题面准备交付计划，执行前仍需确认</label>
    </>}
  </fieldset>
}

const labels = {
  pending_approval: '等待确认', failed_doc: '云文档创建失败', failed_base: 'Base 登记失败',
  running_doc: '正在创建云文档', running_base: '正在登记 Base', unknown_doc: '云文档结果待核对',
  unknown_base: 'Base 登记结果待核对', base_pending: '已有云文档，待确认登记',
  completed: '交付完成', cancelled: '交付已取消',
}
const canConfirm = new Set(['pending_approval', 'failed_doc', 'failed_base', 'base_pending'])
const canCancel = canConfirm

export function FeishuDelivery({ task, mode, token }) {
  const [view, setView] = useState(null)
  const [title, setTitle] = useState('')
  const [register, setRegister] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const path = '/api/tasks/' + encodeURIComponent(task.id) + '/delivery'
  useEffect(() => {
    setView(null)
    if (!mode || mode === 'off' || !token) return
    let live = true
    let timer
    let attempts = 0
    async function refresh() {
      try {
        const out = await research(path, token)
        if (!live) return
        setView(out)
        const status = out.delivery?.status
        if (status?.startsWith('running_') || (!status && task.research?.feishu_plan && attempts++ < 5)) {
          timer = setTimeout(refresh, 1200)
        }
      } catch (failure) { if (live) setError(failure.message) }
    }
    refresh()
    return () => { live = false; clearTimeout(timer) }
  }, [path, mode, token, task.status, task.research?.feishu_plan])

  if (!mode || mode === 'off') return null
  const plan = view?.agent_plan ?? task.research?.feishu_plan
  const delivery = view?.delivery
  const ready = task.status === 'completed' && task.research?.citation_valid === true && task.sources?.length > 0
    && !['invalid', 'insufficient'].includes(task.research?.quality)
  const simulation = mode === 'mock'
  async function send(action) {
    setBusy(true)
    setError('')
    try {
      const result = await research(path + (action ? '/' + action : ''), token,
        action ? { digest: delivery.digest } : { title, register_base: register })
      setView(previous => ({ ...previous, delivery: result }))
    } catch (failure) {
      setError(failure.message)
      if (failure.message === 'FEISHU_PREVIEW_CHANGED') {
        try { setView(await research(path, token)) } catch { /* The original safe error remains visible. */ }
      }
    }
    finally { setBusy(false) }
  }
  return <section className="surface space-y-3">
    <h2>飞书交付{simulation ? ' · 本地模拟' : ''}</h2>
    {plan && <p className="text-sm">Agent 计划{plan.origin === 'agent_mock' ? '（规则模拟）' : ''} · {
      ({ none: '无写入', publish_document: '创建云文档', publish_and_register: '创建云文档并登记 Base' })[plan.operation]
    }{plan.error && ' · ' + plan.error}</p>}
    {!token && <p className="text-sm">在「技能与运行环境」中输入操作者令牌。</p>}
    {token && !delivery && ready && <div className="grid gap-2">
      <label className="field">发布标题<input maxLength={80} value={title}
        onChange={event => setTitle(event.target.value)} placeholder="留空使用研究题目" /></label>
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={register}
        onChange={event => setRegister(event.target.checked)} />同时登记多维表格</label>
      <Button type="button" disabled={busy} onClick={() => send('')}>预览发布到飞书</Button>
    </div>}
    {!delivery && !ready && task.status === 'completed' && <p className="text-sm">需要带引用且通过校验的报告。</p>}
    {token && delivery && <>
      <p className="text-sm font-medium" role="status">{labels[delivery.status] || delivery.status}</p>
      <p className="text-sm">{delivery.plan.remote_title} · {delivery.plan.folder}
        {delivery.plan.table ? ' → ' + delivery.plan.table : ''}</p>
      <p className="text-sm">{delivery.document_created ? '云文档步骤完成' : '云文档待交付'} · {
        delivery.base_registered ? 'Base 已登记' : (delivery.plan.table ? 'Base 待登记' : '未选择 Base')}</p>
      {delivery.document_url && <a href={delivery.document_url} target="_blank" rel="noreferrer">打开已发布云文档</a>}
      {delivery.error_code && <p role="alert" className="text-sm text-red-800">{delivery.error_code}</p>}
      <details open={delivery.status === 'pending_approval'}><summary>发布内容与版本预览</summary>
        <p className="break-all text-xs">报告版本 {delivery.version}</p>
        {delivery.content_sha256 && <p className="break-all text-xs">发布正文 SHA-256 {delivery.content_sha256}</p>}
        <p className="text-sm">执行身份 {delivery.execution_identity === 'user' ? '飞书用户 · user' : '本地模拟'} · {
          delivery.plan.tools.includes('register_base') ? '创建云文档，随后登记 Base' : '创建云文档'}</p>
        <pre className="max-h-80 overflow-auto whitespace-pre-wrap text-sm">{delivery.markdown}</pre></details>
      <details><summary>操作与恢复记录</summary>
        <ul className="space-y-1 text-sm">{delivery.events.map((event, index) =>
          <li key={index}>{event.at} · {event.action}{event.code && ' · ' + event.code}</li>)}</ul></details>
      <div className="flex flex-wrap gap-2">
        {canConfirm.has(delivery.status) && <Button type="button" disabled={busy}
          onClick={() => send('confirm')}>{delivery.status === 'pending_approval' ? '确认交付' : '确认并恢复未完成步骤'}</Button>}
        {canCancel.has(delivery.status) && <Button type="button" variant="outline" disabled={busy}
          onClick={() => send('cancel')}>取消剩余交付</Button>}
        {delivery.status?.startsWith('unknown_') && <Button type="button" variant="outline" disabled={busy}
          onClick={() => send('reconcile')}>只读核对结果</Button>}
      </div>
    </>}
    {error && <p role="alert" className="text-sm text-red-800">{error}</p>}
  </section>
}

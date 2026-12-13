import { useState, useEffect } from 'react'
import { Button } from '@/components/ui/button'
import { fetchResearch, research } from './api'
import { PageHeading } from './platform'
import './optimization.css'

const status = { pending: '待审核', approved: '已批准', archived: '已归档', rejected: '已拒绝' }
const types = { rag: '资料检索', tool: '工具调用', data: '数据处理', sql: 'SQL 优化', planning: '规划', failure: '失败复盘' }
const layers = { embedding: 'Embedding 向量', rag: 'RAG 检索', sql: 'SQL 结果', semantic: '语义回答 · 关闭' }
const groups = { system: '系统与格式', evidence: '检索证据', state: '任务状态', memory: '长期记忆', experience: '经验',
  goal: '用户目标', skill: '技能', facts: '事实', tools: '工具', workers: '子任务', trace: '轨迹', history: '历史' }
const pct = v => v == null ? '—' : (v * 100).toFixed(1) + '%'
const metric = v => v == null ? '—' : v.toLocaleString('zh-CN', {maximumFractionDigits: 3})
const titles = { experiences: '经验中心', context: '上下文监控', cache: '缓存看板' }
const descriptions = { experiences: '从已执行的任务中审核可复用策略。历史经验只辅助规划，结论仍须本次证据支持。',
  context: '按模型调用核对节点输入、证据与预算。占比按各字段单独计量后归一化。',
  cache: '当前进程最近 10,000 次访问。命中包含合并等待，延迟包括未命中计算，不含前置权限和版本检查。' }

function Experience({ row, change, open }) {
  const [editing, edit] = useState(false)
  const refs = row.evidence_refs
  return <article className="surface op-card">
    <header><span>{types[row.experience_type]} · v{row.version}</span><b data-state={row.status}>{status[row.status]}</b></header>
    <h2>{row.applicable_conditions}</h2>
    <p>{row.recommended_strategy}</p>
    <div className="op-sub">可信度 {pct(row.confidence)}　成功 {row.success_count}　未达完整标准 {row.failure_count}　{row.policy === 'review_only' ? '仅复盘' : '标识符检索'}</div>
    <details><summary>任务依据 · {refs.quality || refs.error || '未完成'}</summary>
      <button className="task-link" onClick={() => open('work', row.source_task_id)}>{row.source_task_id}</button>
      <p>Worker {refs.worker_completed} / {refs.workers}　检索 {refs.rounds} 轮　候选事实 {refs.facts}　SQL {refs.sql_jobs} 项</p>
      <p>{refs.sources.join(' · ')} {refs.tools.map(([name, result]) => name + ' ' + result).join(' / ')}</p>
    </details>
    {editing ? <form onSubmit={e => { e.preventDefault(); change(row, 'edit', Object.fromEntries(new FormData(e.currentTarget))) }}>
      <label>适用条件<input name="conditions" required maxLength={200} defaultValue={row.applicable_conditions}/></label>
      <label>策略说明（不能更改工具权限或执行器）<textarea name="strategy" required maxLength={280} defaultValue={row.recommended_strategy}/></label>
      <Button>保存待审版本</Button> <Button type="button" variant="outline" onClick={() => edit(false)}>取消</Button>
    </form> : <footer>
      {row.status === 'pending' && <><Button onClick={() => change(row,'approve')}>批准</Button>
        <Button variant="outline" onClick={() => edit(true)}>编辑</Button>
        <Button variant="outline" onClick={() => change(row,'reject')}>拒绝</Button></>}
      {row.status !== 'archived' && <Button variant="outline" onClick={() => change(row,'archive')}>归档</Button>}
      <Button variant="ghost" onClick={() => change(row,'delete')}>删除</Button>
    </footer>}
  </article>
}

function CounterStrip({ entries }) {
  return <div className="op-strip surface">{entries.map(([k,v]) => <div key={k}><small>{k}</small><strong>{v}</strong></div>)}</div>
}

function Context({task,open}) {
  const view = task.research, plan = view.experience, events = task.model_events
  return <>
    <CounterStrip entries={[[task.research.model?.model || '模型调用', events.length + ' 次'], ['实际输入 Token',metric(task.usage.input_tokens)],
      ['实际输出 Token',metric(task.usage.output_tokens)],['记忆召回',view.memory?.recalled?.length || 0],
      ['经验采用 / 召回',(plan?.adopted.length || 0) + ' / ' + (plan?.recalled.length || 0)]]}/>
    <article className="surface op-card"><header><h2>规划与执行</h2><Button variant="outline" onClick={() => open('work',task.id)}>任务详情</Button></header>
      {plan ? <><p>{plan.retrieval_changed ? '增加精准检索 · ' + plan.worker : '沿用原检索计划'}　{plan.adopted.join(' ')}</p>
        {Object.entries(plan.ignored).map(([k,v]) => <small key={k}>{k} · {v}</small>)}</> : <p>本次没有可用的相关经验。</p>}
      {view.memory?.recalled.map(id => <small key={id}>{id} · {view.memory.used.includes(id) ? '采用' : '召回'}</small>)}
    </article>
    <div className="surface table-scroll"><table className="platform-table">
      <thead><tr>{['节点 / Worker','实际输入 / 输出','压缩前 → 后','输入预算','上下文构成 · 证据编号'].map(x=><th key={x}>{x}</th>)}</tr></thead>
      <tbody>{events.map(e => {const c=e.context;return <tr key={e.call}>
        <td>{e.call} · {e.stage}<small>{e.subtask_id || e.status}</small></td><td>{metric(e.input_tokens)} / {metric(e.output_tokens)}</td>
        {!c ? <td colSpan={3}>无分项采样</td> : <><td>{c.before} → {c.after}<small>{c.measure === 'qwen_tokenizer' ? 'Qwen 分词器' : 'UTF-8 估算上界'}</small></td>
        <td>{pct(c.after/c.limit)}<progress max={c.limit} value={c.after}/></td><td><div className="op-mix">{Object.entries(c.shares).map(([key,v])=>
          <span key={key}>{groups[key]||key} {pct(v)}</span>)}</div><small>{c.evidence.filter(Boolean).join(' · ')}</small></td></>}
      </tr>})}</tbody>
    </table></div>
  </>
}

function Cache({data}) {
  return <><CounterStrip entries={data.rows.map(row => [layers[row.name],pct(row.hit_rate)])}/>
    <div className="surface table-scroll"><table className="platform-table"><thead><tr>
    {['类型','请求','命中 / 未命中','合并','淘汰','TTL 上限','平均 ms','P95 ms','避免重复计算'].map(x=><th key={x}>{x}</th>)}
    </tr></thead><tbody>{data.rows.map(r=><tr key={r.name}><td>{layers[r.name]}</td><td>{r.requests}</td>
      <td>{r.hits} / {r.misses}</td><td>{r.joined}</td><td>{r.evictions}</td><td>{r.ttl} s</td><td>{metric(r.avg_ms)}</td>
      <td>{metric(r.p95_ms)}</td><td>{r.avoided}</td></tr>)}</tbody></table></div>
    <p className="op-sub">{data.enabled ? '按权限隔离 · 进程内缓存' : '已关闭缓存'}　仅统计授权范围。无身份任务请单独选择任务查看。语义试验不接入在线报告。</p></>
}

export function Optimization({page,token,overview,open}) {
  const [id,setId]=useState(''), [seconds,period]=useState('86400'), [name,filter]=useState('')
  const [data,set]=useState(null), [error,fail]=useState(''), [rev,refresh]=useState(0)
  const cache=page==='cache', context=page==='context'
  const task=id || (context ? overview?.find(t=>t.model_calls)?.id : '')
  const path=cache ? '/api/cache/stats?' + new URLSearchParams({seconds,task_id:id,name})
    : context ? task && '/api/tasks/'+task : '/api/experiences'
  useEffect(()=>{
    set(null);fail('')
    if(!path || (!token&&!context)) return
    let current=true
    research(path,token).then(x=>{if(current)set(x)}).catch(e=>{if(current)fail(e.message)})
    return ()=>{current=false}
  },[path,token,rev,context])
  async function change(row,action,fields={}) {
    if(['approve','delete','archive'].includes(action) && !confirm('确认'+({approve:'批准',delete:'永久删除',archive:'归档'})[action]+'这条经验？')) return
    try {
      await fetchResearch('/api/experiences/'+row.experience_id,token,action==='delete'?{method:'DELETE'}:{
        method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,version:row.version,...fields})})
      refresh(v=>v+1)
    } catch(e){fail(e.message)}
  }
  return <section className="op-page">
    <PageHeading title={titles[page]} description={descriptions[page]} action={<Button variant="outline" onClick={()=>refresh(v=>v+1)}>刷新</Button>}/>
    {!token&&!context ? <Button onClick={()=>open('skills')}>前往设置验证操作员身份</Button> : <>
      <div className="op-filters">{(cache||context) && <select value={task||''} aria-label="选择任务" onChange={e=>setId(e.target.value)}>
        {cache&&<option value="">当前身份全部任务</option>}{overview?.map(t=><option key={t.id} value={t.id}>{t.id.slice(0,7)} · {t.question.slice(0,48)}</option>)}</select>}
      {cache && <select aria-label="时间段" value={seconds} onChange={e=>period(e.target.value)}>
        <option value="900">最近 15 分钟</option><option value="3600">最近 1 小时</option><option value="86400">最近 24 小时</option></select>}
      {!context && <select aria-label="筛选" value={name} onChange={e=>filter(e.target.value)}><option value="">全部{cache?'缓存':'状态'}</option>
        {Object.entries(cache?layers:status).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>}</div>
      {error && <p role="alert">{error}</p>}
      {!data ? !error && <p className="page-empty">{path?'正在读取…':'尚无模型调用'}</p> : cache ? <Cache data={data}/> : context ?
      <Context task={data} open={open}/> : <div className="op-grid">{data.some(x=>!name||x.status===name) ? data.filter(x=>!name||x.status===name)
        .map(x=><Experience key={x.experience_id+x.version} row={x} change={change} open={open}/>) : <p>暂无符合条件的经验</p>}</div>}
    </>}
  </section>
}
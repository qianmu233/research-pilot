import {useState,useEffect} from 'react'
import {Check,ChevronDown,Cloud,Monitor,Settings2,RefreshCw,Download,Trash2} from 'lucide-react'
import {research,SESSION} from './api'
import './models.css'

const size = n => n >= 1e9 ? (n/1e9).toFixed(2)+' GB' : Math.ceil(n/1e6)+' MB'
const request = (path,body) => research('/api/models'+path,SESSION,body)
const cloudHint = m => !m.configured?'未配置':m.status==null?'已配置 · 未测试':m.status?'模型目录可访问':'未通过连接检查'
const localHint = m => size(m.size)+' · '+(!m.available?'不兼容':m.loaded?'已加载':'未加载')
const state = h => !h?'检测中':h.api?'服务在线':h.running?'接口异常':h.installed?'服务未启动':'未检测到安装'

export function useModels(server,account) {
  const enabled = server?.model_registry
  const key='rp.local-default.'+account?.id
  const [value,setValue]=useState(()=>localStorage.getItem(key))
  const [data,update]=useState(null)
  const [tick,bump]=useState(0)
  useEffect(()=>{
    if(!enabled)return
    let live=true,timer
    async function poll(){
      let result
      try{result=await request('')}catch{result={failed:true}}
      if(live){
        update(prev=>JSON.stringify(prev)===JSON.stringify(result)?prev:result)
        timer=setTimeout(poll,result.progress?.running?1000:result.local?.api?20000:5000)
      }
    }
    poll()
    return ()=>{live=false;clearTimeout(timer)}
  },[enabled,tick])
  if(!enabled)return null
  const local=(data?.local?.models||[]).map(m=>({...m,provider:'ollama',hint:localHint(m)}))
  const cloud=(data?.cloud||[]).map(m=>({...m,available:m.configured&&m.status!==false,hint:cloudHint(m)}))
  const mock=data?.manage&&server.profiles.mock?{name:'Mock',provider:'mock',ref:'mock',available:true}:null
  const current=value||data?.local?.preferred
  const selected=[...local,...cloud,mock].find(m=>m && m.ref===current)
  function choose(ref){
    // Only local defaults persist. Paid use is always an explicit session choice.
    if(ref.startsWith('local:'))localStorage.setItem(key,ref)
    setValue(ref)
  }
  return {data,local,cloud,mock,current,selected,choose,refresh:()=>bump(n=>n+1)}
}

export function ModelPicker({catalog,visible,toggle,open}){
  const {data,local,cloud,mock,selected,choose}=catalog
  function item(m){
    return <button key={m.ref} disabled={!m.available} onClick={()=>{choose(m.ref);toggle('')}}>
      {m.provider==='ollama'?<Monitor/>:<Cloud/>}<span>{m.name}<small>{m.hint}</small></span>
      {selected?.ref===m.ref&&<Check/>}</button>
  }
  return <div className="picker registry">
    <button aria-label="切换模型" onClick={()=>toggle('model')}><span>{selected?.name || (data?'选择模型':'检测中…')}</span><ChevronDown size={16}/></button>
    {visible&&<div className="pop">
      <h4>本地模型 · {state(data?.local)}</h4>{local.map(item)}
      {data?.manage&&<><h4>云端模型 · 管理员</h4>{cloud.map(item)}
        {mock&&<button onClick={()=>{choose('mock');toggle('')}}>Mock · 模拟测试</button>}</>}
      <button onClick={open}><Settings2/>模型管理</button>
    </div>}
  </div>
}

export function ModelsPage({catalog}){
  const {data,local,cloud,selected,choose,refresh}=catalog
  const [busy,setBusy]=useState('')
  const [notice,say]=useState('')
  const [name,edit]=useState('')
  const h=data?.local, job=data?.progress
  async function run(label,fn){
    setBusy(label);say('')
    try{say(await fn())}catch(e){say(e.message)}
    finally{setBusy('');refresh()}
  }
  function manage(action,name){
    const verb=action==='pull'?'下载':'删除'
    run('正在核对模型信息',async()=>{
      const plan=await request('/manage/'+action,{name})
      if(!window.confirm('确认'+verb+' '+plan.name+'？\n'+(action==='pull'?'预计磁盘占用（未扣除共享层）':'将影响本机所有账号')+' · '+size(plan.size)))return '已取消'
      await request('/manage/confirm',{name:plan.name,confirmation:plan.confirmation})
      return verb+'请求已提交'
    })
  }
  return <section className="modelhub">
    <header><div><h1>模型管理</h1><p>切换仅影响新任务。本地选择会保存在当前浏览器。</p></div>
      <button onClick={()=>run('刷新中',async()=>{await request('');return '已刷新'})} disabled={!!busy}><RefreshCw/>刷新</button></header>
    <div aria-live="polite">{busy||notice|| (data?.failed?'无法读取模型信息，请重试':'')}</div>
    <article><header><h2><Monitor/>本地模型</h2><b>{state(h)} {h?.version}</b></header>
      {!h?.api && <p>请在本机启动 Ollama，或从 <a href="https://ollama.com/download/windows" target="_blank" rel="noreferrer">官网安装</a> 后刷新。
        {data?.manage&&h?.installed&&<button disabled={!!busy} onClick={()=>run('正在启动',async()=> (await request('/start',{})).api?'已就绪':'启动失败')}>启动服务</button>}</p>}
      {h?.api&&!local.length&&<p>未安装模型，请{data.manage?'在下方输入模型名并确认下载':'联系管理员下载'}。</p>}
      {local.map(m=><div className="modelrow" key={m.ref}>
        <div><strong>{m.name}</strong><p>{m.hint}{m.loaded&&m.vram!=null&&(m.vram?' · 显存 '+size(m.vram):' · CPU')}
          {m.check&&(m.check.ok?' · 推理通过 '+m.check.seconds+' s':' · 推理失败')}</p></div>
        <button disabled={!!busy||!m.available} onClick={()=>run('本机推理中…',async()=> (await request('/check',{name:m.name})).ok?'实际推理通过':'未获得有效回复')}>测试推理</button>
        {m.ref===selected?.ref?<b>当前模型</b>:<button disabled={!m.available} onClick={()=>choose(m.ref)}>设为默认</button>}
        {data.manage&&<button title={m.loaded?'请先卸载运行中的模型':'删除模型'} disabled={m.loaded||!!busy||job?.running} onClick={()=>manage('delete',m.name)}><Trash2/>删除</button>}
      </div>)}
      {data?.manage&&h?.api&&<div className="modelrow"><input placeholder="模型名，例如 qwen3:0.6b" value={name} onChange={e=>edit(e.target.value)}/>
        <button disabled={!name.trim()||!!busy||job?.running} onClick={()=>manage('pull',name.trim())}><Download/>查看下载大小</button></div>}
      {job?.name&&<p>{job.name} · {({pulling:'下载中',success:'下载完成',failed:'下载失败',deleted:'已删除'})[job.status]}
      {job.total&&<> <progress value={job.completed} max={job.total}/> {size(job.completed)} / {size(job.total)}</>}</p>}
    </article>
    {data?.manage&&<article><header><h2><Cloud/>云端模型</h2><small>仅管理员 · 后端环境配置</small></header>
      {cloud.map(m=><div className="modelrow" key={m.ref}><div><strong>{m.name}</strong><p>{m.hint}</p></div>
        <button disabled={!!busy||!m.configured} onClick={()=>run('读取模型目录…',async()=> (await request('/cloud/'+m.ref,{})).ok?'模型目录校验通过，未执行生成':'未找到模型或无法连接')}>测试连接</button>
        <button disabled={!m.available||m.ref===selected?.ref} onClick={()=>choose(m.ref)}>{m.ref===selected?.ref?'当前模型':'本次使用'}</button>
      </div>)}
      <p>连接检查仅读取模型目录。云端推理可能产生费用，刷新页面后恢复本地优先。</p>
    </article>}
  </section>
}

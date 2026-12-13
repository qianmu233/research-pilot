import {useEffect, useRef, useState} from 'react'
import {ArrowUp, Bot, Check, Clipboard, Ellipsis, FileText, Paperclip, RotateCcw, Search, Square, Telescope, X} from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import hljs from 'highlight.js/lib/core'
import python from 'highlight.js/lib/languages/python'
import javascript from 'highlight.js/lib/languages/javascript'
import typescript from 'highlight.js/lib/languages/typescript'
import java from 'highlight.js/lib/languages/java'
import sql from 'highlight.js/lib/languages/sql'
import json from 'highlight.js/lib/languages/json'
import bash from 'highlight.js/lib/languages/bash'
import 'highlight.js/styles/github.css'
import {download, fetchResearch, research, uploadFile} from './api'
import {RetailResults} from './retail'
import './chat.css'

for(const [name, language] of Object.entries({python,javascript,typescript,java,sql,json,bash})) hljs.registerLanguage(name,language)
const alias={py:'python',js:'javascript',ts:'typescript',sh:'bash',shell:'bash'}
const root='/api/chat/conversations'
const posts = {'Content-Type':'application/json'}
const labels={pending:'待执行',running:'执行中',completed:'已完成',interrupted:'等待恢复',cancelled:'已取消',failed:'执行失败',timed_out:'超时'}
const errors={CHAT_NOT_FOUND:'会话不存在或当前账号无权访问。',CHAT_CONTEXT_LIMIT:'问题超出当前模型的上下文上限，请缩短问题或拆分附件。',CHAT_BUSY:'当前模型请求较多，请稍后重试。',
  MODEL_UNAVAILABLE:'模型不可用，请检查 Ollama 或切换到已安装模型。', LOCAL_MODEL_UNAVAILABLE:'暂无可用本地模型，请在模型管理检查 Ollama。',
  CHAT_TIMEOUT:'生成超时，请重试。',CHAT_EXECUTION_FAILED:'无法完成请求，请检查模型或本机服务。',CHAT_EMPTY_RESPONSE:'模型没有返回可展示的回答。',
  CHAT_ALREADY_GENERATING:'该会话仍在生成，请稍后重试。',CHAT_CLOUD_CONSENT_REQUIRED:'使用云端模型前，请确认发送本轮问题、相关会话和附件片段。',
  CHAT_TASK_LENGTH:'Agent 任务需要 8～2,000 字的明确需求。',CHAT_ATTACHMENT_UNAVAILABLE:'文件不可用或不属于当前账号。'}
const textError=error=>errors[error?.message||error]||error?.message||error

function group(iso) {
  const today=new Date(); today.setHours(0,0,0,0)
  const when=new Date(iso)
  if(when>=today) return '今天'
  today.setDate(today.getDate()-1)
  if(when>=today) return '昨天'
  today.setDate(today.getDate()-6)
  return when>=today?'最近七天':'更早'
}

export function ChatSidebar({token, selected, revision, open, tasks}) {
  const [search,setSearch]=useState('')
  const [records,setRecords]=useState(null)
  const [more,setMore]=useState(false)
  const [error,setError]=useState('')
  const [menu,setMenu]=useState(null)
  const [action,setAction]=useState(null)
  const [working,setWorking]=useState(false)
  const [refresh,refreshList]=useState(0)
  const dialog=useRef(null)
  useEffect(()=>{
    const controller=new AbortController()
    const timer=setTimeout(async()=>{
      try {
        const response=await fetchResearch(root+'?q='+encodeURIComponent(search),token,{signal:controller.signal})
        const data=await response.json()
        setRecords(data.items);setMore(data.more);setError('')
      }catch(e){if(!controller.signal.aborted)setError(textError(e))}
    },search?200:0)
    return ()=>{clearTimeout(timer);controller.abort()}
  },[token,search,revision,refresh])
  useEffect(()=>{
    if(action && !dialog.current.open) dialog.current.showModal()
  },[action])
  const sections=Object.groupBy(records||[],record=>group(record.updated_at))
  async function loadMore(){
    setWorking(true)
    try {
      const data=await research(root+'?offset='+records.length+'&q='+encodeURIComponent(search),token)
      const known=new Set(records.map(row=>row.id))
      setRecords([...records,...data.items.filter(row=>!known.has(row.id))]);setMore(data.more)
    }catch(e){setError(textError(e))}
    finally{setWorking(false)}
  }
  async function save(e){
    e.preventDefault()
    const buttons=dialog.current
    const title=new FormData(e.currentTarget).get('title')?.trim()
    if(action.type==='rename'&&!title) return
    setWorking(true)
    try{
      await fetchResearch(root+(action.item?'/'+action.item.id:''),token,action.type==='rename'
        ? {method:'PATCH',headers:posts,body:JSON.stringify({title})}:{method:'DELETE'})
      if(action.type!=='rename'&&(!action.item||action.item.id===selected)) open(null)
      buttons.close();refreshList(n=>n+1)
    }catch(e){setError(textError(e));buttons.close()}
    finally{setWorking(false)}
  }
  return <div className="conversations chat-history">
    <label><Search/><input aria-label="搜索历史对话" placeholder="搜索历史对话" maxLength={100}
      value={search} onChange={e=>{setSearch(e.target.value);setMenu(null)}}/></label>
    <div className="history-caption"><strong>历史对话</strong><button type="button" disabled={working}
      onClick={()=>setAction({type:'clear'})}>清空</button></div>
    <div className="history-scroll">
      {error&&<small role="alert">{error}</small>}
      {!records&&!error&&<small>正在读取会话…</small>}
      {records?.length===0&&<small>{search?'未找到对话':'发送消息后，对话会出现在这里。'}</small>}
      {Object.entries(sections).map(([name,items])=><section key={name}><h3>{name}</h3>{items.map(item=>
        <div className="chat-history-row" key={item.id}>
          <button title={item.title} className={item.id===selected?'chosen':''} onClick={()=>{setMenu(null);open(item.id)}}>{item.title}</button>
          <button aria-label={`对话操作：${item.title}`} aria-expanded={menu===item.id} onClick={()=>setMenu(menu===item.id?null:item.id)}><Ellipsis size={16}/></button>
          {menu===item.id&&<div className="chat-history-actions">
            <button onClick={()=>{setMenu(null);setAction({type:'rename',item})}}>重命名</button>
            <button onClick={()=>{setMenu(null);setAction({type:'delete',item})}}>删除</button>
          </div>}
        </div>)}</section>)}
      {more&&<button disabled={working} onClick={loadMore}>加载更早的对话</button>}
    </div>
    <button className="chat-tasks-link" onClick={tasks}><Telescope size={15}/> 历史 Agent 任务</button>
    <dialog ref={dialog} className="chat-dialog" aria-labelledby="chat-dialog-title" onClose={()=>setAction(null)}>
      {action&&<form onSubmit={save}>
        <h2 id="chat-dialog-title">{action.type==='rename'?'重命名对话':action.type==='clear'?'清空个人聊天记录？':'删除这条对话？'}</h2>
        {action.type==='rename'?<input key={action.item.id} name="title" aria-label="对话标题" defaultValue={action.item.title} required maxLength={80} autoFocus/>:
          <p>{action.type==='clear'?'这将永久清空你的会话及消息。':'这将永久删除这条会话及消息。'}已创建的任务、报告和交付记录会保留。</p>}
        <div><button type="button" onClick={()=>dialog.current.close()}>取消</button>
          <button type="submit" disabled={working}>{action.type==='rename'?'保存':'确认删除'}</button></div>
      </form>}
    </dialog>
  </div>
}

function Copy({value,label='复制回答'}) {
  const [feedback,setFeedback]=useState('')
  return <button type="button" className="chat-icon" aria-label={label} title={feedback||label} onClick={async()=>{
    try{await navigator.clipboard.writeText(value);setFeedback('已复制')}
    catch{setFeedback('无法复制')}
  }}>{feedback==='已复制'?<Check size={15}/>:<Clipboard size={15}/>}
    <span className="sr-only" role="status">{feedback}</span></button>
}

function CodeBlock({children}) {
  const code=children?.props
  const raw=String(code?.children||'').replace(/\n$/,'')
  const declared=/language-([\w+-]+)/.exec(code?.className||'')?.[1]
  const language=alias[declared]||declared
  const highlighted=language && hljs.getLanguage(language) ? hljs.highlight(raw,{language}).value : null
  return <div className="chat-code"><header><span>{declared||'文本'}</span><Copy value={raw} label="复制代码"/></header>
    <pre>{highlighted!==null?<code className="hljs" dangerouslySetInnerHTML={{__html:highlighted}}/>:<code>{raw}</code>}</pre>
  </div>
}

function ChatMarkdown({value}) {
  return <div className="document chat-markdown"><Markdown remarkPlugins={[remarkGfm]} components={{
    pre: CodeBlock, img:({alt})=><span>{alt||'图片'}</span>,
    a:({href,children})=><a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
    table:({children})=><div className="chat-table-scroll"><table>{children}</table></div>
  }}>{value}</Markdown></div>
}

function ChatTask({id,overview,open,token,retail}) {
  const task=overview?.find(row=>row.id===id)
  const [notice,setNotice]=useState('')
  const complete=task?.status==='completed'
  async function exportReport(){
    try {
      const report=await research('/api/tasks/'+id+'/report',token)
      download(new Blob([report.markdown],{type:'text/markdown;charset=utf-8'}),'report-'+id.slice(0,8)+'.md')
    }catch(e){setNotice(textError(e))}
  }
  return <div className="chat-task"><Telescope size={20}/><div>
    <strong>{retail?'经营分析任务':'Agent 调研任务'}</strong>
    <span className="chat-task-status">{labels[task?.status]||'已创建'}</span>
    <p>{task?.question||'任务详情提供进度、证据和报告。'}</p>
    <div><button onClick={()=>open('work',id)}>{complete?'查看完整报告':'查看任务进度'}</button>
      {complete&&<button onClick={exportReport}>导出报告</button>}</div>
    {notice&&<p role="alert">{notice}</p>}
  </div></div>
}

async function events(response, callback) {
  const reader=response.body.getReader(), decoder=new TextDecoder()
  let buffer=''
  try {
    while(true){
      const {value,done}=await reader.read()
      if(done)break
      buffer+=decoder.decode(value,{stream:true})
      const lines=buffer.split('\n')
      buffer=lines.pop()
      for(const line of lines) if(line)callback(JSON.parse(line))
    }
  }finally{reader.releaseLock()}
}

export function ChatPage({id,token,health,opened,revision,overview,open,onTask}) {
  const [messages,setMessages]=useState([])
  const [more,setMore]=useState(false)
  const [loading,setLoading]=useState(Boolean(id))
  const [busy,setBusy]=useState(false)
  const [draft,setDraft]=useState('')
  const [file,setFile]=useState(null)
  const [intent,setIntent]=useState('auto')
  const [consent,approve]=useState(false)
  const [error,fail]=useState('')
  const running=useRef(null), current=useRef(id), end=useRef(null), box=useRef(null), alive=useRef(true)
  const cloud=['deepseek','openai'].includes(health?.model_backend)
  useEffect(()=>{
    alive.current=true
    return ()=>{alive.current=false;running.current?.abort()}
  },[])
  useEffect(()=>{
    if(current.current===id && running.current) return
    current.current=id
    setMessages([]);setMore(false);fail('');setLoading(Boolean(id))
    if(!id){setDraft('');setFile(null);return}
    const controller=new AbortController()
    fetchResearch(root+'/'+id,token,{signal:controller.signal}).then(resp=>resp.json()).then(data=>{
      if(!controller.signal.aborted){setMessages(data.messages);setMore(data.more);setLoading(false)}
    }).catch(e=>{if(!controller.signal.aborted){fail(textError(e));setLoading(false)}})
    return ()=>controller.abort()
  },[id,token])
  useEffect(()=>{
    const pane=box.current
    if(pane && (busy||pane.scrollHeight-pane.scrollTop-pane.clientHeight<260)) end.current?.scrollIntoView({block:'end'})
  },[messages,busy])
  useEffect(()=>approve(false),[health?.model_ref,health?.model_backend])
  async function earlier(){
    try{
      const panel=box.current, height=panel.scrollHeight, scroll=panel.scrollTop
      const data=await research(root+'/'+id+'?before='+messages[0].ordinal,token)
      if(current.current!==id)return
      setMessages(rows=>[...data.messages,...rows]);setMore(data.more)
      requestAnimationFrame(()=>{panel.scrollTop=scroll+panel.scrollHeight-height})
    }catch(e){fail(textError(e))}
  }
  async function send(e,regenerate=false){
    e?.preventDefault()
    const prompt=draft.trim()
    if(running.current || (!regenerate&&!prompt) || loading) return
    const controller=new AbortController()
    running.current=controller;setBusy(true);fail('')
    let answerId,finished=false,doc
    try{
      if(!regenerate&&file){
        doc=await uploadFile('/api/files',token,file)
        if(doc.status!=='ready')throw new Error('文件未能解析，请检查格式或上传文本版。')
      }
      if(controller.signal.aborted)return
      const choice={provider:health?.model_backend||'ollama',model_ref:health?.model_ref,cloud_consent:cloud&&consent}
      const path=root+(id?'/'+id:'')+(regenerate?'/regenerate':'/messages')
      const response=await fetchResearch(path,token,{method:'POST',headers:posts,signal:controller.signal,
        body:JSON.stringify(regenerate?choice:{...choice,content:prompt,intent,document_id:doc?.document_id})})
      await events(response,part=>{
        if(part.event==='start'){
          answerId=part.assistant.id
          current.current=part.conversation.id
          if(!id)opened(part.conversation.id)
          setMessages(rows=>part.regenerate?[...rows.slice(0,-1),part.assistant]:[...rows,part.user,part.assistant])
          if(!regenerate){setDraft('');setFile(null)}
          revision()
        }
        if(part.event==='delta')setMessages(rows=>rows.map(row=>row.id===answerId?{...row,content:row.content+part.text}:row))
        if(part.event==='end'){
          finished=true
          setMessages(rows=>rows.map(row=>row.id===answerId?part.message:row))
          if(part.message.metadata.task_id)onTask()
          revision()
        }
      })
      if(!finished)throw new Error('连接已中断，可重新生成回答。')
    }catch(e){if(!controller.signal.aborted&&alive.current)fail(textError(e))}
    finally{
      running.current=null
      if(alive.current){
        if(!finished&&answerId)setMessages(rows=>rows.map(row=>row.id===answerId?{...row,status:'stopped'}:row))
        setBusy(false);approve(false)
      }
    }
  }
  const last=messages.at(-1)
  const ready=!loading&&!busy&&Boolean(draft.trim())
  return <main className="chat-room">
    <div className="chat-transcript" ref={box}>
      {loading?<p className="chat-muted" role="status">正在恢复会话…</p>:!messages.length?<section className="chat-welcome">
        <span className="emblem"><Bot size={24}/></span><h1>今天，我能帮你做什么？</h1>
        <p>问一个问题，上传文件，或发起经营分析和深度调研。</p>
        <div>{['RAG 和 MCP 有什么区别？','查询 2011 年 11 月的净销售额','生成 2011 年 11 月经营复盘报告'].map(example=>
          <button key={example} onClick={()=>setDraft(example)}>{example}</button>)}</div>
      </section>:<>
        {more&&<button className="chat-earlier" onClick={earlier}>加载更早的消息</button>}
        {messages.map(row=>row.role==='user'?<article className="chat-user" key={row.id}>
          {row.metadata.filename&&<span className="filetag"><FileText size={14}/>{row.metadata.filename}</span>}
          <p>{row.content}</p>
        </article>:<article className="chat-answer" key={row.id}>
          <div className="chat-avatar" aria-label="助手"><Bot size={18}/></div><div className="chat-answer-body">
            {row.metadata.retail&&<><p className="chat-muted">Online Retail II · {row.metadata.retail.query.start} 至 {row.metadata.retail.query.end}（不含结束日）</p>
              <RetailResults results={row.metadata.retail.results}/></>}
            {row.metadata.task_id&&<ChatTask id={row.metadata.task_id} token={token} overview={overview} open={open} retail={row.metadata.route==='retail_task'}/>}
            {row.content&&<ChatMarkdown value={row.content}/>}
            {row.status==='generating'&&<span className="chat-muted" role="status">{row.metadata.route?.endsWith('task')||row.metadata.route==='research'?'正在创建 Agent 任务…':'正在回复…'}</span>}
            {row.status==='stopped'&&<p className="chat-muted">已停止生成</p>}
            {row.status==='failed'&&<p role="alert">{textError(row.metadata.error)}</p>}
            {row.status!=='generating'&&<div className="chat-actions">
              {row.content&&<Copy value={row.content}/>}
              {row.id===last.id&&row.metadata.route==='chat'&&<button className="chat-icon" aria-label="重新生成" title="重新生成" disabled={busy||(cloud&&!consent)}
                onClick={()=>send(null,true)}><RotateCcw size={15}/></button>}
              {row.metadata.provider==='mock'&&<small>Mock 演示</small>}
            </div>}
          </div>
        </article>)}
      </>}
      <div ref={end}/>
    </div>
    <form className="chat-composer" onSubmit={send}>
      {file&&<button className="filetag" type="button" onClick={()=>setFile(null)}><FileText size={15}/>{file.name}<X size={14}/></button>}
      <textarea aria-label="输入消息" placeholder="发送消息，或上传文件…" value={draft} maxLength={4000} onChange={e=>setDraft(e.target.value)}
        onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();if(ready)e.currentTarget.form.requestSubmit()}}}/>
      <div className="chat-composer-tools">
        <label title="添加 PDF、TXT 或 Markdown"><Paperclip size={17}/><span>添加文件</span><input className="sr-only" aria-label="上传聊天文件"
          type="file" accept=".pdf,.txt,.md,.docx" disabled={busy} onChange={e=>{if(e.target.files[0])setFile(e.target.files[0]);e.target.value=''}}/></label>
        <select aria-label="请求模式" value={intent} disabled={busy} onChange={e=>setIntent(e.target.value)}>
          <option value="auto">智能分流</option><option value="chat">仅对话</option><option value="agent">Agent 任务</option>
        </select>
        {busy?<button type="button" className="chat-send" aria-label="停止生成" title="停止生成" onClick={()=>running.current?.abort()}><Square size={15}/></button>:
          <button className="chat-send" aria-label="发送消息" disabled={!ready}><ArrowUp size={20}/></button>}
      </div>
      {cloud&&<label className="chat-cloud"><input type="checkbox" checked={consent} onChange={e=>approve(e.target.checked)}/>
        同意本次向 {health.model_name} 发送问题、相关聊天上下文和附件片段</label>}
      {error&&<p role="alert">{error}</p>}
    </form>
  </main>
}

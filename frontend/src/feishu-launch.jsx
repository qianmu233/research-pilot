import {useEffect,useState} from 'react'
import {ClipboardCheck, Layers} from 'lucide-react'
import {research, SESSION} from './api'

const endpoint = '/api/auth/feishu/exchange'
const errors = {
  FEISHU_LINK_EXPIRED_OR_USED: '免密链接已过期、已使用，或当前账号已不可用。请在飞书私聊发送「打开任务」和卡片短编号获取新入口。',
  FEISHU_BROWSER_ACCOUNT_CONFLICT: '此浏览器属于另一个账号。请先退出当前工作台账号，或使用独立的浏览器窗口。',
  FEISHU_USE_NEW_LINK: '此链接已达到确认次数上限，请在飞书私聊获取新入口。',
  ORIGIN_REQUIRED: '请在运行工作台的电脑上从飞书打开本机链接。'
}

export function FeishuLaunch() {
  const [expired,setExpired]=useState('')
  const [code,setCode]=useState('')
  const [copied,setCopied]=useState(false)
  const [attempt,setAttempt]=useState(0)
  useEffect(()=>{
    const retry=()=>{if(location.hash)setAttempt(count=>count+1)}
    window.addEventListener('hashchange',retry)
    return ()=>window.removeEventListener('hashchange',retry)
  },[])
  useEffect(()=>{
    setCode('')
    setExpired('')
    setCopied(false)
    const raw = new URLSearchParams(location.hash.slice(1)).get('grant')
    history.replaceState(null,'',location.pathname)
    if (!/^[a-zA-Z0-9_-]{43}$/.test(raw || '')) {
      setExpired(errors.FEISHU_LINK_EXPIRED_OR_USED)
      return
    }
    let live=true, timer, busy=false
    const exchange=async ()=>{
      if (!live || busy || document.prerendering || document.visibilityState!=='visible') return
      busy=true
      try {
        const data=await research(endpoint, SESSION, {grant:raw})
        if (!live) return
        if (/^[a-f0-9]{32}$/.test(data.task || '')) {
          localStorage.setItem('rp.authChanged',crypto.randomUUID())
          location.replace('/?task='+data.task)
          return
        }
        if(data.code) setCode(data.code)
        if(data.status!=='pending') throw new Error('UNEXPECTED_RESPONSE')
        timer=setTimeout(exchange,2200)
      }catch(error){
        if(live) setExpired(errors[error.message]||'无法完成免密登录。请检查本地工作台后从飞书获取新链接。')
      }finally{busy=false}
    }
    const wake=()=>{clearTimeout(timer); exchange()}
    document.addEventListener('visibilitychange',wake)
    document.addEventListener('prerenderingchange',wake)
    exchange()
    return ()=>{
      live=false
      clearTimeout(timer)
      document.removeEventListener('visibilitychange',wake)
      document.removeEventListener('prerenderingchange',wake)
    }
  },[attempt])
  const phrase='确认登录 '+code
  return <main className="sign"><section>
    <span className="brand-mark"><Layers size={21}/></span>
    <h1>飞书免密登录</h1><p>电商经营助手</p>
    {expired ? <p role="alert">{expired}</p> : code ? <>
      <p>这是此浏览器的首次验证。请在你发起经营任务的飞书机器人私聊中发送下方短句。</p>
      <p>只确认你此刻在本机浏览器看到的短句。</p>
      <p><code>{phrase}</code></p>
      <button className="ink" onClick={async()=>{try {await navigator.clipboard.writeText(phrase);setCopied(true)} catch {setCopied(false)}}}>
        <ClipboardCheck size={16}/>{copied?'已复制':'复制确认短句'}
      </button>
      <p role="status">等待同一飞书账号确认，确认后自动打开任务。</p>
    </> : <p role="status">正在校验本机免密链接…</p>}
    <div className="auth-link"><a href="/">返回工作台</a></div>
  </section></main>
}

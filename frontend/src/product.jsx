import { useEffect, useState } from 'react'
import { Layers, ChevronDown, Check, PanelLeft, SquarePen, MessagesSquare, Library, Telescope,
  ChartColumn, ListChecks, Settings2, LogOut, ShieldCheck, Users, Activity, Puzzle,
  Brain, Archive, FlaskConical, Send, Settings, Gauge, ArrowLeft, HardDrive, ClipboardCheck,
  KeyRound, ArrowLeftRight, CircleUserRound, Monitor, Cloud, Bot, X, ArrowRight, FolderOpen, FileText } from 'lucide-react'
import { bindAccount, fetchResearch, research, SESSION } from './api'
import './product.css'
import {ModelPicker} from './models'
import {ChatSidebar} from './chat'

const title = '电商经营助手'
const models = [
  ['deepseek', 'DeepSeek Flash', Cloud, '云端模型 · 提交前需授权'],
  ['ollama', '本地 Qwen', Monitor, '本机推理'],
  ['mock', 'Mock', Bot, '仅用于模拟测试']
]
const retailNav = [
  ['retail-home','经营概览',Gauge], ['retail-assistant','经营助手',MessagesSquare],
  ['retail-analysis','经营分析',ChartColumn], ['retail-diagnosis','波动诊断',Activity],
  ['retail-report','经营报告',ClipboardCheck], ['retail-knowledge','业务知识库',Library]
]
const memberNav = [
  ['chat','智能对话',MessagesSquare], ['work','深度调研',Telescope],
  ['analytics','智能数据分析',ChartColumn], ['knowledge','企业知识库',Library], ['tasks','我的任务',ListChecks]
]
const consoleNav = [
  ['home','系统总览',Gauge], ['users','用户管理',Users], ['monitor','Agent 运行监控',Activity],
  ['knowledge','知识库管理',Library], ['tools','MCP 与 Skills',Puzzle], ['memory','长期记忆',Brain],
  ['experiences','经验中心',Archive], ['context','上下文监控',ChartColumn], ['cache','缓存看板',HardDrive],
  ['benchmarks','实验评测',FlaskConical], ['delivery','飞书交付管理',Send],
  ['cases','综合验收',ClipboardCheck], ['skills','系统设置',Settings]
]

function Brand() {
  return <span className="brand-mark"><Layers size={21} strokeWidth={2.2}/></span>
}

const messages = {
  LOGIN_THROTTLED:'尝试过于频繁，请一分钟后再试。', INVALID_LOGIN:'用户名或密码有误，或账号已停用。',
  USERNAME_TAKEN:'用户名已被使用，请换一个。', PASSWORD_LENGTH:'密码长度不符合要求，首尾空格不计入最小长度。',
  INVALID_CREDENTIAL_FORMAT:'请检查用户名格式和密码长度。', PROTECTED_OWNER:'历史工作区所有者只能自行修改密码。',
  LAST_ADMIN:'必须保留至少一名有效管理员。', ADMIN_REQUIRED:'此操作需要管理员权限。',
  ACCOUNT_REQUIRED:'当前为内部操作者会话，请先用用户名登录。', ORIGIN_REQUIRED:'请从本机统一工作台重新登录。'
}

function refreshIdentity() {
  localStorage.setItem('rp.authChanged', crypto.randomUUID())
  location.reload()
}

function Credentials({submit, label, minimum, mode='login', name=''}) {
  const [busy, setBusy] = useState(false)
  const [error, fail] = useState('')
  const login = mode==='login'
  async function send(event) {
    event.preventDefault()
    const form = event.currentTarget
    const {repeat, ...data} = Object.fromEntries(new FormData(form))
    if (!login && repeat!==data.password) return fail('两次输入的密码不一致。')
    if (login) data.remember = !!data.remember
    setBusy(true); fail('')
    try { await submit(data); form.reset() }
    catch(e) {
      fail(mode==='change' && e.message==='INVALID_LOGIN' ? '当前密码不正确。' :
        messages[e.message] || '操作未完成，请检查服务连接后重试。')
    } finally { setBusy(false) }
  }
  return <form onSubmit={send} className="credentials">
    {!['reset','change'].includes(mode) && <label>用户名<input name="username" required autoComplete="username" defaultValue={name}
      pattern="[A-Za-z0-9_.\-]{3,40}" title="3–40 位英文字母、数字、点、下划线或短横线" placeholder={login?'请输入用户名':'3–40 位字母、数字或 . _ -'} /></label>}
    {mode==='create' && <label>角色<select name="role"><option value="USER">普通用户</option><option value="ADMIN">管理员</option></select></label>}
    {mode==='change' && <label>当前密码<input name="current" type="password" required autoComplete="current-password" maxLength={128}/></label>}
    <label>{login || mode==='register'?'密码':'新密码'}<input name="password" type="password" minLength={minimum} maxLength={128} required
      autoComplete={login?'current-password':'new-password'} placeholder={login?'请输入密码':minimum+'–128 个字符'} /></label>
    {!login && <label>确认密码<input name="repeat" type="password" required autoComplete="new-password" maxLength={128} placeholder="请再次输入密码"/></label>}
    {login && <label className="remember"><input name="remember" type="checkbox" defaultChecked/>记住登录状态 7 天</label>}
    {error && <p role="alert">{error}</p>}
    <button className="ink" disabled={busy}>{busy?'请稍候…':label} <ArrowRight size={16}/></button>
  </form>
}

export function Entry({children}) {
  const [state, set] = useState(null)
  const [error, fail] = useState('')
  const [register, toggle] = useState(false)
  const [created, createdName] = useState('')
  useEffect(() => {
    let active = true
    async function load() {
      const health = await research('/health')
      const account = health.account_mode ? await research('/api/account', SESSION) : null
      if (active) {bindAccount(account?.id); set({health, account})}
    }
    function invalidate(e) { if(e.key==='rp.authChanged' || e.persisted) location.reload() }
    window.addEventListener('storage',invalidate)
    window.addEventListener('pageshow',invalidate)
    load().catch(()=>fail('工作台无法连接，请检查统一启动窗口。'))
    return () => { active = false; window.removeEventListener('storage',invalidate); window.removeEventListener('pageshow',invalidate) }
  }, [])
  if (!state) return <main className="sign">{error || '正在连接工作台…'}</main>
  if (!state.account || state.account.role) return children(state)
  return <main className="sign"><section>
    <Brand/><h1>{register?'创建账号':'登录工作台'}</h1><p>{title}</p>
    {state.account.initialized ? <>
      {created && <div role="status" className="auth-success">注册成功，请登录你的个人工作区。</div>}
      <Credentials key={String(register)} mode={register?'register':'login'} minimum={state.account.minimum} name={created}
        label={register?'注册':'登录'} submit={async data=>{
          if(register) {
            await research('/api/account/register', SESSION, data)
            createdName(data.username); toggle(false)
          } else {
            await research('/api/account/login',SESSION,data); refreshIdentity()
          }
        }}/>
      <div className="auth-link">{register?'已有账号？':'还没有账号？'}<button onClick={()=>{createdName('');toggle(!register)}}>{register?'返回登录':'注册新账号'}</button></div>
    </> : <div className="setup"><h2>首次使用</h2>此环境未启用本机演示账号，请联系管理员在本机完成初始化。<button className="ink" onClick={()=>location.reload()}>刷新</button></div>}
  </section></main>
}

export function PasswordPage({account}) {
  return <section className="surface max-w-lg"><h2>修改密码</h2>
    <p>更新 {account.username} 的密码后，所有设备需要重新登录。</p>
    <Credentials minimum={account.minimum} label="保存新密码" mode="change" submit={async data=>{
      await research('/api/account/password',SESSION,data); refreshIdentity()
    }}/></section>
}

export function UsersPage({account}) {
  const [rows, set] = useState(null)
  const [notice, tell] = useState('')
  const [panel, show] = useState(null)
  const path='/api/admin/users'
  async function refresh() {
    try { set(await research(path,SESSION)) } catch(e) {tell(messages[e.message] || '读取用户失败')}
  }
  useEffect(()=>{refresh()},[])
  async function action(row, op, data, text) {
    if(!confirm(text+'？此账号的现有登录将失效。')) return
    try {
      await research(path+'/'+row.id+'/'+op,SESSION,data)
      tell('用户信息已更新'); await refresh()
    } catch(e){tell(messages[e.message] || '更新失败，请刷新后再试。')}
  }
  return <><div className="section-top"><h1 className="text-2xl font-semibold">用户管理</h1>
    <button className="ink" onClick={()=>{tell('');show(panel?null:{})}}>{panel?'取消':'添加用户'}</button></div>
    {panel && <section className="surface max-w-lg"><h2>{panel.id?'重置密码 · '+panel.username:'添加用户'}</h2>
      <p>{panel.id?'保存后此账号需重新登录。':'管理员拥有账号管理权限，个人数据保持隔离，不会获得 ERP 或飞书授权。'}</p>
      <Credentials key={panel.id||'new'} minimum={account.minimum} mode={panel.id?'reset':'create'} label={panel.id?'保存新密码':'创建账号'} submit={async ({role,...data})=>{
        await research(panel.id?path+'/'+panel.id+'/password':role==='ADMIN'?'/api/admin/administrators':path,SESSION,data)
        tell(panel.id?'已重置密码':'账号已创建');show(null);await refresh()
      }}/></section>}
    {notice && <p role="status">{notice}</p>}
    <section className="surface overflow-auto">{rows ? <table className="platform-table users-table"><thead><tr>
      <th>账号</th><th>角色</th><th>状态</th><th>管理</th></tr></thead><tbody>
      {rows.map(row=>{
        const role=row.role==='USER'?'ADMIN':'USER'
        const text=role==='ADMIN'?'设为管理员':'设为普通用户'
        const status=row.enabled?'停用':'启用'
        return <tr key={row.id}><td>{row.username}{row.id===account.id?'（我）':''}</td>
          <td>{row.role==='ADMIN'?'管理员':'普通用户'}</td><td>{row.enabled?'正常':'已停用'}</td>
          <td>{row.owner?'历史工作区所有者':row.id===account.id?'请在头像菜单修改密码':<div className="flex flex-wrap gap-4">
            <button className="text-action" onClick={()=>action(row,'role',{role},'将 '+row.username+' '+text)}>{text}</button>
            <button className="text-action" onClick={()=>{show(row);tell('')}}>重置密码</button>
            <button className="text-action" onClick={()=>action(row,row.enabled?'disable':'enable',{},status+' '+row.username)}>{status}</button>
          </div>}</td></tr>
      })}</tbody></table>:'正在读取账号…'}</section></>
}

export function Shell({catalog,account, admin, switchView, choose, page, health, open, chatId, chatRevision, token, selected, children}) {
  const [collapsed, collapse] = useState(false)
  const [mobile, drawer] = useState(false)
  const [menu, toggle] = useState('')
  const [error, fail] = useState('')
  const navigation = admin ? consoleNav : [...(health?.retail_enabled?retailNav:[]),...memberNav]
  const model = models.find(row=>row[0]===health?.model_backend)
  function go(next,id) {open(next,id);drawer(false);toggle('')}
  async function leave(switching) {
    try {
      await research('/api/auth/feishu/forget',SESSION,{})
      await fetchResearch('/api/session',SESSION,{method:'DELETE'})
      if (switching) localStorage.removeItem('rp.client')
      refreshIdentity()
    } catch { fail('退出失败，请重试') }
  }
  function changeView() {switchView(!admin);go(admin?'chat':'home')}
  useEffect(()=>{
    const escape = e=>{if(e.key==='Escape'){toggle('');drawer(false)}}
    document.addEventListener('keydown',escape)
    return ()=>document.removeEventListener('keydown',escape)
  },[])
  return <div className={'product '+(admin?'console ':'personal ')+(collapsed?'slim ':'')+(mobile?'drawer':'')}>
    {mobile && <button aria-label="收起菜单" className="scrim" onClick={()=>drawer(false)}/>}
    {menu && <button aria-label="关闭弹窗" className="dismiss" onClick={()=>toggle('')}/>}
    <aside className="rail">
      <header><Brand/><strong>{admin?'经营分析管理控制台':'电商经营助手'}</strong>
        <button aria-label="收起侧栏" onClick={()=>{collapse(true);drawer(false)}}><PanelLeft/></button></header>
      <button className="navitem new" onClick={()=>admin?changeView():go('chat')}>{admin?<ArrowLeft/>:<SquarePen/>}{admin?'返回工作台':'新建对话'}</button>
      <nav>{navigation.map(([key,label,Icon])=>
        <button key={key} className={'navitem '+(page===key && !selected?'chosen':'')} onClick={()=>go(key)}><Icon/>{label}</button>)}</nav>
      {!admin && <ChatSidebar token={token} selected={chatId} revision={chatRevision} open={id=>go('chat',id)} tasks={()=>go('tasks')}/>}
      <footer>
        {menu==='profile' && <div className="pop">
          <button onClick={()=>{switchView(false);go('chat')}}><Monitor/>用户工作台</button>
          {account.role==='ADMIN' && <button onClick={()=>{switchView(true);go('home')}}><ShieldCheck/>管理控制台</button>}
          {catalog&&<button onClick={()=>go('models')}><Monitor/>模型管理</button>}
          <button onClick={()=>{switchView(false);go('personal')}}><Settings2/>个人设置</button>
          {account.id!=='operator' && <button onClick={()=>{switchView(false);go('password')}}><KeyRound/>修改密码</button>}
          <button onClick={()=>leave(true)}><ArrowLeftRight/>切换账号</button>
          <button onClick={()=>leave(false)}><LogOut/>退出登录</button>
        </div>}
        <button className="profile" aria-label="账号菜单" onClick={()=>toggle('profile')}><span>{account.username[0].toUpperCase()}</span>{account.username}<ChevronDown/></button>
      </footer>
    </aside>
    <section className="canvas">
      <header className="topline">
        <button className="showrail" aria-label="展开侧栏" onClick={()=>{collapse(false);drawer(window.innerWidth<=800)}}><PanelLeft/></button>
        {admin?<strong>{navigation.find(row=>row[0]===page)?.[1]||(page==='models'?'模型管理':'任务详情')}</strong>:
        catalog?<ModelPicker catalog={catalog} visible={menu==='model'} toggle={toggle} open={()=>go('models')}/>:
        <div className="picker"><button aria-label="切换模型" onClick={()=>toggle('model')}>{model?.[1] || '模型不可用'}<ChevronDown size={16}/></button>
          {menu==='model' && <div className="pop">{models.filter(([key])=>key!=='mock'||account.role==='ADMIN').map(([key,label,Icon,hint])=>
            <button key={key} disabled={!health?.profiles?.[key]} onClick={()=>{choose(key);toggle('')}}>
              <Icon/><span>{label}<small>{health?.profiles?.[key]?hint:'当前不可用'}</small></span>{model?.[0]===key&&<Check/>}</button>)}</div>}</div>}
        <span className="wordmark">{title}</span>
      </header>
      {error && <p role="alert">{error}</p>}
      {children}
    </section>
  </div>
}

export function Personal({account,children}) {
  return <><section className="surface"><h2>个人设置</h2><div className="flex items-center gap-2"><CircleUserRound/>{account.username} · {account.role==='ADMIN'?'管理员':'普通用户'}</div></section>{children}</>
}

export function LibraryView({library,select}) {
  const [term, filter]=useState('')
  const [item, inspect]=useState(null)
  const docs=library.documents?.filter(row=>row.title?.toLowerCase().includes(term.trim().toLowerCase()))
  return <><div className="section-top"><h1 className="text-2xl font-semibold">企业知识库</h1>
    <input aria-label="查找资料" className="platform-input" type="search" placeholder="筛选已加载资料" onChange={e=>filter(e.target.value)}/></div>
    <section className="surface"><h2><FolderOpen className="inline mr-2" size={20}/>公开技术文档</h2>
      <p className="text-sm text-muted-foreground">{library.corpus?.documents ?? '—'} 篇文档 · {library.corpus?.chunks ?? '—'} 个可引用片段 · 当前加载 {library.documents?.length || 0} 篇</p>
      {library.documentsError || !docs ? <p>{library.documentsError || '正在加载…'}</p> : !docs.length?'没有匹配的资料':docs.map(row=>
        <button className="docrow" key={row.document_id} onClick={()=>inspect(row)}><FileText size={17}/><span>{row.title}</span><ArrowRight size={15}/></button>)}
    </section>
    {item && <><button aria-label="关闭资料" className="dismiss" onClick={()=>inspect(null)}/><aside className="sheet">
      <button aria-label="关闭" onClick={()=>inspect(null)}><X/></button><h2>{item.title}</h2>
      <p>{item.chunks} 个可引用片段</p><p>版本 {item.version} · {item.language}</p><p>{item.repository}</p><small className="break-all">{item.path}</small><p>获取日期 {item.fetched_at}</p>
      {item.source_url?.startsWith('https://') && <a href={item.source_url} target="_blank" rel="noreferrer">查看来源 ↗</a>}
      <button className="ink" onClick={()=>select(item)}>基于此文档调研</button>
    </aside></>}
  </>
}

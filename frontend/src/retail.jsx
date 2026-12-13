import {useEffect,useState} from 'react'
import {ChartColumn, ClipboardCheck, Search, TrendingUp} from 'lucide-react'
import {research} from './api'
import './retail.css'

const START='2011-11-01', END='2011-12-01'
const kinds=[['sales','销售'],['products','商品'],['regions','地区'],['customers','客户'],['returns','退货']]
const money=new Intl.NumberFormat('zh-CN',{style:'currency',currency:'GBP',minimumFractionDigits:2,maximumFractionDigits:2})
const aov=new Intl.NumberFormat('zh-CN',{style:'currency',currency:'GBP',minimumFractionDigits:4,maximumFractionDigits:4})
const count=new Intl.NumberFormat('zh-CN')
const percent=new Intl.NumberFormat('zh-CN',{style:'percent',minimumFractionDigits:2,maximumFractionDigits:2})
const pct=value=>value==null?'无可比数据':percent.format(value)
const examples=['查询2011年11月的净销售额及订单数','分析2011年11月相比10月的销售变化和主要贡献','分析2011年11月客户复购与RFM','生成2011年11月经营复盘报告']
const labels={net_gbp:'净销售额',orders:'有效订单',aov_gbp:'正向成交客单价',active:'活跃客户'}

function Bars({title,rows,field='net_gbp',label='label',format=money.format}){
  const max=Math.max(1,...rows.map(r=>Math.abs(Number(r[field]))))
  return <section className="retail-chart"><h3>{title}</h3>{rows.length?rows.map((r,i)=>
    <div className="retail-bar" key={i}><span title={r[label]}>{r[label]}</span><div>
      <i className={Number(r[field])<0?'negative':''} style={{width:(Math.abs(Number(r[field]))/max*100)+'%'}}/>
    </div><strong>{format(r[field])}</strong></div>):<p>暂无数据</p>}</section>
}

export function RetailResults({results}){
  if(!results)return null
  const {sales,products,regions,customers,returns,diagnosis}=results
  return <>
    {Object.values(results).some(row=>row.error)&&<p role="alert">部分章节缺少数据，请查看报告详情。</p>}
    {sales&&!sales.error&&<>
      <dl className="retail-kpis">{Object.entries(labels).map(([key,name])=><div key={key}><dt>{name}</dt><dd>
        {sales[key]==null?'—': key==='aov_gbp'?aov.format(sales[key]):key==='net_gbp'?money.format(sales[key]):count.format(sales[key])}
      </dd></div>)}</dl>
      {sales.positive_valid_amount_gbp!=null&&<p className="retail-delta">客单价分子为正向成交额 {money.format(sales.positive_valid_amount_gbp)}，分母为有效订单。净销售额另计取消、退货等带符号调整。</p>}
      {sales.previous&&<p className="retail-delta">上期 {money.format(sales.previous.net_gbp)} · 变化 <strong>{money.format(sales.delta_gbp)}</strong> · {pct(sales.growth)}</p>}
      <Bars title="净销售趋势" rows={sales.trend} label="period"/>
    </>}
    <div className="retail-panels">
      {products?.leaders&&<Bars title="商品净销售排名" rows={products.leaders}/>}
      {products?.volume_leaders&&<Bars title="商品净件数排名" rows={products.volume_leaders} field="units" format={value=>Number(value).toLocaleString('zh-CN')}/>}
      {regions?.leaders&&<Bars title="地区净销售排名" rows={regions.leaders}/>}
      {customers?.segments&&<div className="retail-chart"><h3>客户与复购</h3><p>活跃 {count.format(customers.active)} · 新客 {count.format(customers.new)} · 老客 {count.format(customers.returning)}</p>
        <p>复购客户 {count.format(customers.repeat)} · 复购率 {pct(customers.repeat_rate)}</p>
        <Bars title="RFM 分群" rows={Object.entries(customers.segments).map(([label,n])=>({label,n}))} field="n" format={count.format}/></div>}
      {returns&&!returns.error&&<div className="retail-chart"><h3>退货及取消</h3><p>{count.format(returns.return_lines)} 条 · {count.format(returns.cancelled_orders)} 张取消发票</p><strong>{money.format(returns.return_gbp)}</strong></div>}
      {diagnosis&&!diagnosis.error&&Object.entries(diagnosis).map(([dim,row])=><div className="retail-contributions" key={dim}>
        {row.error?<p role="alert">当前维度缺少数据。</p>:<>
        <h3>{{sku:'商品',country:'地区',customer:'匿名客户'}[dim]}贡献 · {money.format(row.delta_gbp)}</h3>
        <p>各维度单独核对净变动。</p><div className="retail-panels">
          <Bars title="正向贡献" rows={row.positive} field="delta_gbp"/>
          <Bars title="负向贡献" rows={row.negative} field="delta_gbp"/>
        </div></>}</div>)}
    </div>
  </>
}

export function RetailPage({page,token,health,open}){
  const [start,setStart]=useState(START),[end,setEnd]=useState(END)
  const [previousStart,setPreviousStart]=useState('2011-10-01'),[previousEnd,setPreviousEnd]=useState(START)
  const [compare,setCompare]=useState(false),[modelPlan,setModelPlan]=useState(false)
  const [kind,setKind]=useState('sales'),[grain,setGrain]=useState('day')
  const [question,setQuestion]=useState(''),[country,setCountry]=useState(''),[sku,setSku]=useState('')
  const [result,setResult]=useState(null),[catalog,setCatalog]=useState(null)
  const [knowledge,setKnowledge]=useState([])
  const [busy,setBusy]=useState(false),[error,setError]=useState('')
  const review=page==='retail-report', diagnosis=page==='retail-diagnosis', assistant=page==='retail-assistant'
  const name={'retail-home':'经营概览','retail-assistant':'经营助手','retail-analysis':'经营分析',
    'retail-diagnosis':'波动诊断','retail-report':'经营报告','retail-knowledge':'业务知识库'}[page]
  useEffect(()=>{
    if(!health.retail_enabled)return
    let active=true
    research('/api/retail',token).then(data=>{if(active)setCatalog(data)}).catch(e=>{if(active)setError(e.message)})
    if(page==='retail-home'){
      setBusy(true)
      const call=kind=>research('/api/retail',token,{query:{kind,start:START,end:END,grain:'day',top:6}})
      Promise.all(['sales','products','regions'].map(call)).then(values=>{
        if(active)setResult({...values[0],results:Object.assign({},...values.map(v=>v.results))})
      }).catch(e=>{if(active)setError(e.message)}).finally(()=>{if(active)setBusy(false)})
    }
    return ()=>{active=false}
  },[page,token,health.retail_enabled])
  async function submit(e) {
    e.preventDefault()
    setBusy(true);setError('')
    if(page!=='retail-home')setResult(null)
    const query={kind:review?'review':diagnosis?'diagnosis':page==='retail-home'?'sales':kind,start,end,grain,top:10,
      country:country||null,sku:sku||null,...(compare||diagnosis||review?{previous_start:previousStart,previous_end:previousEnd}:{})}
    try{
      if(review){
        const task=await research('/api/retail/tasks',token,{query,question,local_plan:modelPlan,model_ref:modelPlan?health.model_ref:undefined})
        open('work',task.task_id)
      }else if(page==='retail-home'){
        const values=await Promise.all(['sales','products','regions'].map(kind=>research('/api/retail',token,{query:{...query,kind}})))
        setResult({...values[0],results:Object.assign({},...values.map(v=>v.results))})
      }else setResult(await research('/api/retail',token,{query,question}))
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  return <main className="retail-area">
    <header className="retail-heading"><span className="emblem">{review?<ClipboardCheck/>:diagnosis?<TrendingUp/>:<ChartColumn/>}</span>
      <div><h1>{name}</h1><p>Online Retail II · 公开历史交易 · GBP</p></div></header>
    {!health.retail_enabled?<p className="retail-chart">尚未配置零售分析快照。可继续使用通用问答和已有任务。</p>:
    page==='retail-knowledge'?<section className="retail-chart"><h3>指标与数据来源</h3>
      <form className="retail-fields" onSubmit={async e=>{e.preventDefault();setError('');try{setKnowledge(await research('/api/retail/knowledge?query='+encodeURIComponent(question),token))}catch(e){setError(e.message)}}}>
        <label>检索零售资料<input value={question} onChange={e=>setQuestion(e.target.value)} placeholder="如 复购、贡献或有效订单" /></label>
        <button className="retail-primary">检索</button>
      </form>
      {knowledge.map(row=><article className="retail-definition" key={row.title}><strong>{row.title}</strong><p>{row.excerpt}</p></article>)}
      {catalog&&<><p>去重后 {catalog.source.rows.toLocaleString('zh-CN')} 行 · 2009-12-01 至 2011-12-09</p>
        <a href={catalog.source.source} target="_blank" rel="noreferrer">UCI 数据来源（CC BY 4.0）</a>
        <dl>{Object.entries(catalog.metrics).map(([id,[name,definition]])=><div className="retail-definition" key={id}><dt>{name}</dt><dd>{definition}</dd></div>)}</dl></>}</section>:
    <form className="retail-form" onSubmit={submit}>
      {assistant&&<div className="retail-ask"><Search size={18}/><input aria-label="经营问题" value={question} onChange={e=>setQuestion(e.target.value)}
        placeholder="查询 2011 年 11 月的销售额、订单数及客单价" required maxLength={500}/></div>}
      {assistant&&<div className="retail-examples">{examples.map((text,index)=>
        <button type="button" key={text} onClick={()=>index===3?open('retail-report'):setQuestion(text)}>{text}</button>)}</div>}
      {page==='retail-analysis'&&<div className="retail-examples">{kinds.map(([value,label])=><button type="button" key={value} aria-pressed={value===kind} onClick={()=>setKind(value)}>{label}</button>)}</div>}
      <div className="retail-fields">
        <label>开始日<input type="date" required value={start} onChange={e=>setStart(e.target.value)}/></label>
        <label>结束日（不含）<input type="date" required value={end} onChange={e=>setEnd(e.target.value)}/></label>
        <label>趋势粒度<select value={grain} onChange={e=>setGrain(e.target.value)}><option value="day">日</option><option value="week">周</option><option value="month">月</option></select></label>
        <label>国家<input value={country} onChange={e=>setCountry(e.target.value)} placeholder="如 United Kingdom"/></label>
        <label>SKU<input value={sku} onChange={e=>setSku(e.target.value)} placeholder="商品编号"/></label>
      </div>
      {!diagnosis&&!review&&<label><input type="checkbox" checked={compare} onChange={e=>setCompare(e.target.checked)}/> 对照周期</label>}
      {(compare||diagnosis||review)&&<div className="retail-fields"><label>对照开始<input type="date" required value={previousStart} onChange={e=>setPreviousStart(e.target.value)}/></label>
        <label>对照结束（不含）<input type="date" required value={previousEnd} onChange={e=>setPreviousEnd(e.target.value)}/></label></div>}
      {review&&health.model_backend==='ollama'&&<label><input type="checkbox" checked={modelPlan} onChange={e=>setModelPlan(e.target.checked)}/> 由本地模型组织复盘优先级</label>}
      <button className="retail-primary" disabled={busy}>{busy?'处理中…':review?'生成复盘任务':'查询'}</button>
    </form>}
    {error&&<p role="alert" className="retail-error">{error}</p>}
    {result&&<div className="retail-result"><p>{result.query.start} 至 {result.query.end}（结束日不计） · <a href={result.source.source}>数据来源</a></p>
      <RetailResults results={result.results}/></div>}
  </main>
}

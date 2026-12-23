import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, clearAuth, isLoggedIn } from './api'

interface CaseItem {
  case_id: string
  case_no: string | null
  title: string | null
  risk_level: string | null
}

const RISK_COLOR: Record<string, string> = {
  critical: '#b91c1c', high: '#ea580c', medium: '#ca8a04', low: '#16a34a',
}

export function Header() {
  const nav = useNavigate()
  return (
    <header className="topbar">
      <span className="brand">紫荆莲 AI 律所 · 律师工作台</span>
      <nav>
        <Link to="/cases">案件列表</Link>
        <Link to="/queue">待办审批</Link>
        <Link to="/crm">CRM</Link>
        <Link to="/pay">支付</Link>
        <Link to="/tools">工具箱</Link>
        <Link to="/progress">客户端查询</Link>
        <Link to="/legal">协议与隐私</Link>
      </nav>
      <button className="link" onClick={() => { clearAuth(); nav('/login') }}>退出</button>
    </header>
  )
}

export function Login() {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const nav = useNavigate()

  useEffect(() => { if (isLoggedIn()) nav('/cases') })

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErr('')
    try {
      const b = await api.post('/auth/login', { username, password })
      localStorage.setItem('access_token', b.access_token)
      localStorage.setItem('refresh_token', b.refresh_token)
      localStorage.setItem('csrf_token', b.csrf_token)
      nav('/cases')
    } catch (e: any) {
      setErr(e.message)
    }
  }

  return (
    <div className="center">
      <form className="card login" onSubmit={submit}>
        <h2>律师工作台登录</h2>
        <input placeholder="用户名" value={username} onChange={e => setUsername(e.target.value)} />
        <input placeholder="密码" type="password" value={password} onChange={e => setPassword(e.target.value)} />
        {err && <p className="error">{err}</p>}
        <button type="submit">登录</button>
        <p className="hint"><Link to="/legal">服务协议与隐私政策</Link></p>
      </form>
    </div>
  )
}

export function Cases() {
  const [items, setItems] = useState<CaseItem[]>([])
  const [description, setDescription] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')

  const load = async () => {
    // 队列 + 已知案件合并展示（轻量：从队列与最近审计拉取）
    try {
      const q = await api.get<{ items: CaseItem[] }>('/workbench/queue')
      setItems(q.items)
    } catch { /* 401 由守卫处理 */ }
  }
  useEffect(() => { load() }, [])

  const start = async (e: React.FormEvent) => {
    e.preventDefault()
    if (description.length < 10) { setMsg('委托描述至少 10 字'); return }
    setBusy(true); setMsg('管道执行中（真实 LLM，约 5-9 分钟），请勿关闭页面…')
    try {
      const b = await api.post('/workbench/cases/start', { description })
      setMsg(b.awaiting_lawyer
        ? `案件 ${b.case_id} 已完成 AI 编排，进入待办审批队列`
        : `案件 ${b.case_id}：${b.degraded ? '已降级人工（' + (b.degrade_reason || '') + '）' : '处理中'}`)
      setDescription('')
      load()
    } catch (e: any) {
      setMsg(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page">
      <h1>案件列表与风险概览</h1>
      <form className="card" onSubmit={start}>
        <h3>发起新案件编排</h3>
        <textarea rows={4} placeholder="委托描述（如：我于2024年1月入职某公司，未签订书面劳动合同，拖欠工资…）"
          value={description} onChange={e => setDescription(e.target.value)} />
        <button disabled={busy}>{busy ? '执行中…' : '发起编排'}</button>
        {msg && <p className="hint">{msg}</p>}
      </form>
      <h2>待办审批（{items.length}）</h2>
      {items.length === 0 && <p className="hint">暂无待审批案件</p>}
      {items.map(c => (
        <Link key={c.case_id} to={`/cases/${c.case_id}`} className="card row">
          <span className="badge" style={{ background: RISK_COLOR[c.risk_level || 'low'] }}>{c.risk_level}</span>
          <span>{c.case_no}</span>
          <span className="muted">{c.title}</span>
        </Link>
      ))}
    </div>
  )
}

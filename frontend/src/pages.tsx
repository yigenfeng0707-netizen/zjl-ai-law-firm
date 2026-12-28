import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, clearAuth, isLoggedIn, setAuth } from './api'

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
  const [canKb, setCanKb] = useState(false)
  const [canDigital, setCanDigital] = useState(false)
  const [canOps, setCanOps] = useState(false)
  const [clientOnly, setClientOnly] = useState(false)
  const [unread, setUnread] = useState(0)
  useEffect(() => {
    if (!isLoggedIn()) { setCanKb(false); setCanDigital(false); setCanOps(false); setClientOnly(false); return }
    api.get<{ roles?: string[] }>('/auth/me')
      .then(m => {
        const roles = m.roles || []
        setClientOnly(roles.length > 0 && roles.every(r => r === 'client'))
        setCanKb(roles.some(r => ['admin', 'super_admin', 'managing_partner'].includes(r)))
        setCanDigital(roles.some(r => ['admin', 'super_admin', 'managing_partner', 'lawyer', 'paralegal'].includes(r)))
        setCanOps(roles.some(r => ['admin', 'super_admin', 'managing_partner', 'finance', 'qa', 'compliance'].includes(r)))
      })
      .catch(() => { setCanKb(false); setCanDigital(false); setCanOps(false) })
  }, [])
  useEffect(() => {
    if (!isLoggedIn()) return
    let alive = true
    const tick = () => {
      api.get<{ unread_count: number }>('/notifications/unread-count')
        .then(d => { if (alive) setUnread(d.unread_count) })
        .catch(() => {})
    }
    tick()
    const t = setInterval(tick, 30000)
    return () => { alive = false; clearInterval(t) }
  }, [])
  return (
    <header className="topbar">
      <span className="brand">紫荆莲 AI 律所 · {clientOnly ? '客户门户' : '律师工作台'}</span>
      <nav aria-label="主导航">
        {clientOnly ? (
          <>
            <Link to="/portal">我的案件</Link>
            <Link to="/legal">协议与隐私</Link>
          </>
        ) : (
          <>
            <Link to="/cases">案件列表</Link>
            <Link to="/evidence">材料入卷</Link>
            <Link to="/queue">待办审批</Link>
            <Link to="/review">律师复核</Link>
            <Link to="/crm">CRM</Link>
            <Link to="/pay">支付</Link>
            <Link to="/tools">工具箱</Link>
            <Link to="/legal">协议与隐私</Link>
            {canDigital && <Link to="/digital-staff">AI 律师助理</Link>}
            {canKb && <Link to="/admin/kb">知识运营</Link>}
          </>
        )}
        <Link to="/notifications">
          通知中心{unread > 0 && <span className="badge" style={{ background: '#dc2626', marginLeft: 4 }}>{unread > 99 ? '99+' : unread}</span>}
        </Link>
        {canOps && <Link to="/ops-insights">成本与链路</Link>}
      </nav>
      <button
        className="link"
        onClick={async () => {
          try { await api.post('/auth/logout', {}) } catch { /* 会话已失效也可本地清理 */ }
          clearAuth()
          nav('/login')
        }}
      >退出</button>
    </header>
  )
}

export function Login() {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [email, setEmail] = useState('')
  const [licenseNo, setLicenseNo] = useState('')
  const [mfaCode, setMfaCode] = useState('')
  const [needMfa, setNeedMfa] = useState(false)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const nav = useNavigate()

  useEffect(() => {
    if (!isLoggedIn()) return
    api.get<{ roles?: string[] }>('/auth/me')
      .then(m => {
        const roles = m.roles || []
        nav(roles.length > 0 && roles.every(r => r === 'client') ? '/portal' : '/cases')
      })
      .catch(() => {})
  }, [nav])

  const saveAuth = async (b: { access_token: string; refresh_token: string; csrf_token: string }) => {
    // 必须走 setAuth：同步 api.ts 模块变量，否则 isLoggedIn() 仍为 false，Guard 会踢回 /login
    setAuth(b.access_token, b.refresh_token, b.csrf_token)
    try {
      const me = await api.get<{ roles?: string[] }>('/auth/me')
      const roles = me.roles || []
      nav(roles.length > 0 && roles.every(r => r === 'client') ? '/portal' : '/cases')
    } catch {
      nav('/cases')
    }
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErr('')
    setBusy(true)
    try {
      if (mode === 'login') {
        const payload: any = { username, password }
        if (needMfa && mfaCode.trim()) payload.mfa_code = mfaCode.trim()
        const b = await api.post('/auth/login', payload)
        await saveAuth(b)
      } else {
        if (!/^\S+@\S+\.\S+$/.test(email)) { setErr('请输入正确的邮箱地址'); return }
        if (licenseNo.trim().length < 6) { setErr('请输入正确的执业证号'); return }
        if (password.length < 8) { setErr('密码至少 8 位'); return }
        const b = await api.post('/auth/register', {
          email, password, license_no: licenseNo.trim(), role_codes: ['lawyer'],
        })
        await saveAuth(b)
      }
    } catch (e: any) {
      if (e.code === 'MFA_REQUIRED' || e.code === 'MFA_INVALID') {
        setNeedMfa(true)
        setErr(e.code === 'MFA_REQUIRED' ? '该账号已开启 MFA，请输入身份验证器动态码或恢复码' : '动态验证码错误或已失效，请重试')
      } else {
        setErr(e.message)
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="center">
      <form className="card login" onSubmit={submit} aria-label={mode === 'login' ? '登录表单' : '律师注册表单'}>
        {mode === 'login' ? (
          <>
            <h2>紫荆莲工作台登录（律师 / 客户）</h2>
            <label htmlFor="login-username">用户名 / 邮箱</label>
            <input id="login-username" placeholder="用户名 / 邮箱" autoComplete="username" value={username} onChange={e => setUsername(e.target.value)} />
            <label htmlFor="login-password">密码</label>
            <input id="login-password" placeholder="密码" type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} />
            {needMfa && (
              <>
                <label htmlFor="login-mfa">动态码 / 恢复码</label>
                <input
                  id="login-mfa"
                  placeholder="6 位动态码 / 一次性恢复码"
                  value={mfaCode}
                  onChange={e => setMfaCode(e.target.value)}
                  autoComplete="one-time-code"
                />
              </>
            )}
            {err && <p className="error" role="alert">{err}</p>}
            <button type="submit" disabled={busy}>{busy ? '登录中…' : '登录'}</button>
            <p className="hint">
              执业律师没有账号？{' '}
              <button type="button" className="link" onClick={() => { setErr(''); setMode('register') }}>律师注册</button>
              {' · '}<Link to="/legal">服务协议与隐私政策</Link>
            </p>
          </>
        ) : <>
          <h2>律师注册</h2>
          <label htmlFor="reg-email">邮箱（作为登录账号）</label>
          <input id="reg-email" placeholder="邮箱（作为登录账号）" autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} />
          <label htmlFor="reg-license">执业证号</label>
          <input id="reg-license" placeholder="执业证号" value={licenseNo} onChange={e => setLicenseNo(e.target.value)} />
          <label htmlFor="reg-password">密码（至少 8 位）</label>
          <input id="reg-password" placeholder="密码（至少 8 位）" type="password" autoComplete="new-password" value={password} onChange={e => setPassword(e.target.value)} />
          {err && <p className="error" role="alert">{err}</p>}
          <button type="submit" disabled={busy}>{busy ? '注册中…' : '注册并登录'}</button>
          <p className="hint">
            已有账号？{' '}
            <a href="#" onClick={e => { e.preventDefault(); setErr(''); setMode('login') }}>返回登录</a>
            {' · '}<Link to="/legal">服务协议与隐私政策</Link>
          </p>
        </>}
      </form>
    </div>
  )
}

export function Cases() {
  const [items, setItems] = useState<CaseItem[]>([])
  const [description, setDescription] = useState('')
  const [caseLevel, setCaseLevel] = useState('secret')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [reviewStatus, setReviewStatus] = useState<string | null>(null)

  const load = async () => {
    // 队列 + 已知案件合并展示（轻量：从队列与最近审计拉取）
    try {
      const q = await api.get<{ items: CaseItem[] }>('/workbench/queue')
      setItems(q.items)
    } catch { /* 401 由守卫处理 */ }
  }
  useEffect(() => {
    load()
    api.get<{ review_status: string | null }>('/auth/me')
      .then(me => setReviewStatus(me.review_status))
      .catch(() => {})
  }, [])

  const start = async (e: React.FormEvent) => {
    e.preventDefault()
    if (reviewStatus === 'pending') { setMsg('账号待主任复核，复核通过前无法接案'); return }
    if (description.length < 10) { setMsg('委托描述至少 10 字'); return }
    setBusy(true); setMsg('案件创建中…')
    try {
      const b = await api.post<{ case_id: string; case_no: string; queued: boolean }>('/workbench/cases/start', { description, level: caseLevel })
      setDescription('')
      setBusy(false)
      setMsg(`案件 ${b.case_no} 已创建，AI 编排中…`)
      pollCase(b.case_id, b.case_no, Date.now())
    } catch (e: any) {
      setMsg(e.message)
      setBusy(false)
    }
  }

  // 异步编排轮询：10s 一次，直到 终审暂停 / 已交付 / 降级人工 / 15 分钟超时
  const pollCase = (caseId: string, caseNo: string, startedAt: number) => {
    window.setTimeout(async () => {
      try {
        const d = await api.get<any>(`/workbench/cases/${caseId}`)
        if (d.delivery) { setMsg(`案件 ${caseNo} 已交付`); load(); return }
        if (d.agents?.LawyerDeskAgent?.awaiting_review) { setMsg(`案件 ${caseNo} 已完成 AI 编排，进入待办审批队列`); load(); return }
        if (String(d.status).includes('blocked')) { setMsg(`案件 ${caseNo} 已降级人工处理`); load(); return }
        const done = Object.values(d.agents || {}).filter(Boolean).length
        if (Date.now() - startedAt > 15 * 60 * 1000) { setMsg(`案件 ${caseNo} 仍在编排中，可稍后在待办审批查看`); return }
        setMsg(`案件 ${caseNo} AI 编排中（${done}/8 个环节完成）…`)
        pollCase(caseId, caseNo, startedAt)
      } catch {
        pollCase(caseId, caseNo, startedAt) // 网络抖动：继续轮询
      }
    }, 10000)
  }

  return (
    <div>
      <Header />
      <div className="page">
      <h1>案件列表与风险概览</h1>
      {reviewStatus === 'pending' && (
        <div className="card" style={{ borderLeft: '4px solid #ca8a04' }}>
          <b>账号待主任复核</b>
          <p className="hint">注册信息已提交，主任复核通过前暂不能发起案件编排；如有疑问请联系主任。</p>
        </div>
      )}
      {reviewStatus === 'rejected' && (
        <div className="card" style={{ borderLeft: '4px solid #b91c1c' }}>
          <b>复核未通过</b>
          <p className="hint">您的律师账号复核未通过，暂不能接案；请联系主任了解详情。</p>
        </div>
      )}
      <form className="card" onSubmit={start}>
        <h3>发起新案件编排</h3>
        <div className="row" style={{ gap: 8, alignItems: 'center', marginBottom: 8 }}>
          <label htmlFor="case-level">委托材料密级</label>
          <select id="case-level" value={caseLevel} onChange={e => setCaseLevel(e.target.value)}>
            <option value="secret">涉密 SECRET（默认：不调公域模型，转线下人工）</option>
            <option value="internal">内部 INTERNAL（已脱敏、非涉密，可走内部受控模型）</option>
            <option value="public">公开 PUBLIC（不含客户隐私或商业秘密）</option>
          </select>
        </div>
        <textarea rows={4} placeholder="委托描述（如：我于2024年1月入职某公司，未签订书面劳动合同，拖欠工资…）"
          value={description} onChange={e => setDescription(e.target.value)} />
        <button disabled={busy}>{busy ? '执行中…' : '发起编排'}</button>
        <p className="hint">铁律⑥：涉密案件默认拒绝公域编排；身份证/银行卡等未脱敏字段即使声明内部级也会被拒绝。</p>
        {msg && <p className="hint">{msg}</p>}
      </form>
      <h2>待办审批（{items.length}）</h2>
      {items.length === 0 && <p className="hint">暂无待审批案件</p>}
      {items.map((c: any) => {
        const isHandoff = c.kind === 'digital_staff_handoff'
        const to = isHandoff
          ? `/digital-staff?role_code=${encodeURIComponent(c.role_code)}&session_id=${encodeURIComponent(c.session_id)}`
          : `/cases/${c.case_id}`
        return (
          <Link key={c.queue_key || c.case_id} to={to} className="card row">
            <span className="badge" style={{ background: isHandoff ? '#b45309' : RISK_COLOR[c.risk_level || 'low'] }}>
              {isHandoff ? '助理转人工' : c.risk_level}
            </span>
            <span>{c.case_no}</span>
            <span className="muted">{c.title}{isHandoff && c.handoff_reason ? ` · ${c.handoff_reason}` : ''}</span>
          </Link>
        )
      })}
      </div>
    </div>
  )
}

interface LawyerRow {
  id: string
  username: string
  email: string
  real_name_masked: string
  license_no: string
  review_status: string
  created_at: string | null
}

export function Review() {
  const [items, setItems] = useState<LawyerRow[]>([])
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  const load = async () => {
    try {
      const q = await api.get<{ items: LawyerRow[] }>('/admin/lawyers?status=pending')
      setItems(q.items)
    } catch (e: any) {
      setErr(e.message)
    }
  }
  useEffect(() => { load() }, [])

  const review = async (id: string, action: 'approve' | 'reject') => {
    setErr(''); setMsg('')
    let reason = ''
    if (action === 'reject') {
      reason = window.prompt('请输入驳回原因（必填）：') || ''
      if (!reason.trim()) return
    }
    try {
      const b = await api.post(`/admin/lawyers/${id}/review`, { action, reason })
      setMsg(`${b.username}：${b.review_status === 'approved' ? '已通过' : '已驳回'}`)
      load()
    } catch (e: any) {
      setErr(e.message)
    }
  }

  return (
    <div>
      <Header />
      <div className="page">
        <h1>律师注册复核（{items.length}）</h1>
        {err && <p className="error">{err}</p>}
        {msg && <p className="hint">{msg}</p>}
        {items.length === 0 && <p className="hint">暂无待复核律师</p>}
        {items.map(u => (
          <div key={u.id} className="card row">
            <span><b>{u.real_name_masked}</b>（{u.username}）</span>
            <span className="muted">{u.email}</span>
            <span className="muted">执业证号 {u.license_no}</span>
            <span className="muted">{u.created_at?.slice(0, 16).replace('T', ' ')}</span>
            <span>
              <button onClick={() => review(u.id, 'approve')}>通过</button>
              {' '}
              <button onClick={() => review(u.id, 'reject')}>驳回</button>
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

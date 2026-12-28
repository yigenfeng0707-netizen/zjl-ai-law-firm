import { useEffect, useState } from 'react'
import { api } from './api'
import { Header } from './pages'

const TICKET_STATUS: Record<string, string> = {
  open: '待受理', accepted: '处理中', resolved: '已解决待确认', closed: '已关闭', rejected: '已驳回',
}
const TICKET_TYPE: Record<string, string> = { consult: '咨询', complaint: '投诉', service: '服务' }
const PRIORITY: Record<string, string> = { high: '高', mid: '中', low: '低' }
const FOLLOWUP_STATUS: Record<string, string> = { pending: '待回访', done: '已完成' }

const STATUS_COLOR: Record<string, string> = {
  open: '#ca8a04', accepted: '#2563eb', resolved: '#16a34a', closed: '#6b7280', rejected: '#b91c1c',
}

/* ================= CRM：客户与工单 ================= */

export function Crm() {
  const [tab, setTab] = useState<'tickets' | 'followups' | 'clients'>('tickets')
  const [tickets, setTickets] = useState<any[]>([])
  const [followups, setFollowups] = useState<any[]>([])
  const [clients, setClients] = useState<any[]>([])
  const [stats, setStats] = useState<any>(null)
  const [detail, setDetail] = useState<any>(null)
  const [msg, setMsg] = useState('')
  const [form, setForm] = useState({ client_id: '', title: '', description: '', type: 'consult', priority: 'mid' })

  const load = () => {
    api.get<any>('/crm/tickets').then(r => setTickets(r.items)).catch(() => {})
    api.get<any>('/crm/followups').then(r => setFollowups(r.items)).catch(() => {})
    api.get<any>('/crm/profiles').then(r => setClients(r.items)).catch(() => {})
    api.get<any>('/crm/stats').then(setStats).catch(() => {})
  }
  useEffect(load, [])

  const createTicket = async (e: React.FormEvent) => {
    e.preventDefault(); setMsg('')
    try {
      await api.post('/crm/tickets', form)
      setForm({ client_id: '', title: '', description: '', type: 'consult', priority: 'mid' })
      setMsg('工单已创建')
      load()
    } catch (e: any) { setMsg(e.message) }
  }

  const act = async (ticketId: string, action: string) => {
    setMsg('')
    try {
      await api.post(`/crm/tickets/${ticketId}/actions`, { action })
      load()
    } catch (e: any) { setMsg(e.message) }
  }

  const openDetail = async (id: string) => {
    setDetail(await api.get(`/crm/tickets/${id}`))
  }

  const recordFollowup = async (id: string) => {
    const summary = prompt('回访摘要：')
    if (!summary) return
    const score = Number(prompt('满意度（1-5）：') || '5')
    try {
      await api.post(`/crm/followups/${id}/record`, { method: 'phone', summary, satisfaction_score: score })
      setMsg('回访已记录')
      load()
    } catch (e: any) { setMsg(e.message) }
  }

  const showTimeline = async (clientId: string) => {
    const r = await api.get<any>(`/crm/clients/${clientId}/timeline`)
    alert(r.items.map((i: any) => `[${i.created_at?.slice(0, 16).replace('T', ' ')}] ${i.event_type}: ${i.content}`).join('\n') || '暂无记录')
  }

  return (
    <div>
      <Header />
      <div className="page">
        <h1>客户关系管理 {stats && <span className="muted">（待处理工单 {stats.open_tickets} · 待回访 {stats.pending_followups}）</span>}</h1>
        <div className="row" style={{ gap: 12, marginBottom: 16 }}>
          {(['tickets', 'followups', 'clients'] as const).map(t => (
            <button key={t} className={tab === t ? 'link active' : 'link'} onClick={() => setTab(t)}>
              {t === 'tickets' ? '工单' : t === 'followups' ? '回访' : '客户档案'}
            </button>
          ))}
        </div>
        {msg && <p className="hint">{msg}</p>}

        {tab === 'tickets' && (
          <>
            <form className="card" onSubmit={createTicket} style={{ display: 'grid', gap: 8, maxWidth: 520 }}>
              <input placeholder="客户 ID" value={form.client_id} onChange={e => setForm({ ...form, client_id: e.target.value })} required />
              <input placeholder="标题" value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} required />
              <textarea placeholder="问题描述" value={form.description} onChange={e => setForm({ ...form, description: e.target.value })} required />
              <div className="row">
                <select value={form.type} onChange={e => setForm({ ...form, type: e.target.value })}>
                  <option value="consult">咨询</option><option value="complaint">投诉</option><option value="service">服务</option>
                </select>
                <select value={form.priority} onChange={e => setForm({ ...form, priority: e.target.value })}>
                  <option value="high">高</option><option value="mid">中</option><option value="low">低</option>
                </select>
                <button>创建工单</button>
              </div>
            </form>
            {tickets.map(t => (
              <div key={t.id} className="card row">
                <span className="badge" style={{ background: STATUS_COLOR[t.status] }}>{TICKET_STATUS[t.status]}</span>
                <span>{t.ticket_no}</span>
                <span className="muted">{t.title}</span>
                <span className="muted">{TICKET_TYPE[t.type]} · {PRIORITY[t.priority]}</span>
                <span className="row" style={{ gap: 6 }}>
                  {t.status === 'open' && <button className="link" onClick={() => act(t.id, 'accept')}>受理</button>}
                  {t.status === 'open' && <button className="link" onClick={() => act(t.id, 'reject')}>驳回</button>}
                  {t.status === 'accepted' && <button className="link" onClick={() => act(t.id, 'resolve')}>解决</button>}
                  {t.status === 'resolved' && <button className="link" onClick={() => act(t.id, 'close')}>关闭</button>}
                  <button className="link" onClick={() => openDetail(t.id)}>详情</button>
                </span>
              </div>
            ))}
          </>
        )}

        {tab === 'followups' && followups.map(f => (
          <div key={f.id} className="card row">
            <span className="badge" style={{ background: f.status === 'pending' ? '#ca8a04' : '#16a34a' }}>{FOLLOWUP_STATUS[f.status]}</span>
            <span className="muted">案件 {f.case_id?.slice(0, 12)}</span>
            <span className="muted">截止 {f.due_at?.slice(0, 10)}</span>
            {f.status === 'pending' && <button className="link" onClick={() => recordFollowup(f.id)}>录入回访</button>}
          </div>
        ))}

        {tab === 'clients' && clients.map(c => (
          <div key={c.client_id} className="card row">
            <span className="badge" style={{ background: c.tier === 'A' ? '#b91c1c' : c.tier === 'B' ? '#ca8a04' : '#16a34a' }}>{c.tier} 级</span>
            <span>{c.name || c.org_name}</span>
            <span className="muted">来源 {c.source_channel}</span>
            <span className="muted">最近联系 {c.last_contact_at?.slice(0, 10) || '—'}</span>
            <button className="link" onClick={() => showTimeline(c.client_id)}>时间线</button>
          </div>
        ))}

        {detail && (
          <div className="card" onClick={() => setDetail(null)} style={{ cursor: 'pointer' }}>
            <h3>{detail.title} <span className="badge" style={{ background: STATUS_COLOR[detail.status] }}>{TICKET_STATUS[detail.status]}</span></h3>
            <p>{detail.description}</p>
            {detail.events?.map((ev: any) => (
              <p key={ev.id} className="muted">{ev.created_at?.slice(0, 16).replace('T', ' ')} · {ev.action} · {ev.from_status} → {ev.to_status}{ev.comment ? ` · ${ev.comment}` : ''}</p>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

/* ================= 支付 ================= */

export function Pay() {
  const [orders, setOrders] = useState<any[]>([])
  const [msg, setMsg] = useState('')
  const [form, setForm] = useState({ subject: '', amount: '' })
  const [reconDate, setReconDate] = useState(new Date().toISOString().slice(0, 10))
  const [recon, setRecon] = useState<any>(null)
  const load = () => api.get<any>('/payment/orders').then(r => setOrders(r.items)).catch(() => {})
  useEffect(() => { load() }, [])

  const create = async (e: React.FormEvent) => {
    e.preventDefault(); setMsg('')
    try {
      const r = await api.post<any>('/payment/orders', { subject: form.subject, amount: Number(form.amount) })
      setForm({ subject: '', amount: '' })
      load()
      if (r.pay?.mode === 'mock') {
        setMsg(`订单 ${r.order_no} 已创建（模拟模式）`)
      } else {
        setMsg(`订单 ${r.order_no} 已创建，正在跳转支付宝收银台…`)
        window.open(r.pay_url, '_blank', 'noopener')
      }
    } catch (e: any) { setMsg(e.message) }
  }

  const mockPay = async (orderNo: string) => {
    setMsg('')
    try {
      await api.post(`/payment/orders/${orderNo}/mock-pay`, {})
      setMsg(`订单 ${orderNo} 模拟支付成功`)
      load()
    } catch (e: any) { setMsg(e.message) }
  }

  const closeOrder = async (orderNo: string) => {
    if (!confirm(`确认关闭订单 ${orderNo}？`)) return
    setMsg('')
    try {
      await api.post(`/payment/orders/${orderNo}/close`, {})
      setMsg(`订单 ${orderNo} 已关闭`); load()
    } catch (e: any) { setMsg(e.message) }
  }

  const refundOrder = async (orderNo: string) => {
    const reason = prompt('退款原因：', '客户申请退款')
    if (reason === null) return
    setMsg('')
    try {
      const r = await api.post<any>(`/payment/orders/${orderNo}/refund`, { reason })
      setMsg(`订单 ${orderNo} 已退款 ¥${r.refund_amount}（退款单号 ${r.refund_no}）`); load()
    } catch (e: any) { setMsg(e.message) }
  }

  const runReconcile = async () => {
    setMsg('')
    try { setRecon(await api.get(`/payment/reconcile?date=${reconDate}`)) } catch (e: any) { setMsg(e.message) }
  }

  const statusText = (s: string) => ({ paid: '已支付', pending: '待支付', refunded: '已退款', closed: '已关闭' } as Record<string, string>)[s] || s
  const statusColor = (s: string) => ({ paid: '#16a34a', pending: '#ca8a04', refunded: '#2563eb', closed: '#6b7280' } as Record<string, string>)[s] || '#6b7280'

  return (
    <div>
      <Header />
      <div className="page">
      <h1>支付订单（支付宝）</h1>
      <form className="card" onSubmit={create} style={{ display: 'grid', gap: 8, maxWidth: 480 }}>
        <input placeholder="科目（如：民事案件代理费）" value={form.subject} onChange={e => setForm({ ...form, subject: e.target.value })} required />
        <input placeholder="金额（元）" type="number" min="0.01" step="0.01" value={form.amount} onChange={e => setForm({ ...form, amount: e.target.value })} required />
        <button>创建订单</button>
      </form>
      {msg && <p className="hint">{msg}</p>}
      <div className="card row" style={{ gap: 8 }}>
        <input type="date" value={reconDate} onChange={e => setReconDate(e.target.value)} />
        <button onClick={runReconcile}>日终对账</button>
        {recon && (
          <span className="muted">
            {recon.date}：订单 {recon.order_count} · 已支付 ¥{recon.paid_amount} · 已退 ¥{recon.refunded_amount} · {recon.matched ? '匹配' : `异常 ${recon.anomalies?.join('；')}`}
          </span>
        )}
      </div>
      {orders.map(o => (
        <div key={o.id} className="card row">
          <span className="badge" style={{ background: statusColor(o.status) }}>
            {statusText(o.status)}
          </span>
          <span>{o.order_no}</span>
          <span className="muted">{o.subject}</span>
          <b>¥ {o.amount}</b>
          {o.status === 'pending' && <button className="link" onClick={() => mockPay(o.order_no)}>模拟支付</button>}
          {o.status === 'pending' && <button className="link" onClick={() => closeOrder(o.order_no)}>关单</button>}
          {o.status === 'paid' && <button className="link" onClick={() => refundOrder(o.order_no)}>退款</button>}
          {o.status === 'refunded' && <span className="muted">退款单 {o.refund_no}</span>}
        </div>
      ))}
      <p className="hint">当前为本地模拟模式；正式上线需在 .env 配置支付宝商户密钥（RSA2 自动启用沙箱/生产网关）。</p>
      </div>
    </div>
  )
}

/* ================= 工具箱：OCR + 电子签章 ================= */

export function Tools() {
  const [tab, setTab] = useState<'ocr' | 'seal' | 'mfa'>('ocr')
  return (
    <div>
      <Header />
      <div className="page">
      <h1>工具箱</h1>
      <div className="row" style={{ gap: 12, marginBottom: 16 }}>
        <button className={tab === 'ocr' ? 'link active' : 'link'} onClick={() => setTab('ocr')}>OCR 识别</button>
        <button className={tab === 'seal' ? 'link active' : 'link'} onClick={() => setTab('seal')}>演示签章</button>
        <button className={tab === 'mfa' ? 'link active' : 'link'} onClick={() => setTab('mfa')}>账号安全（MFA）</button>
      </div>
      {tab === 'ocr' ? <Ocr /> : tab === 'seal' ? <Seal /> : <MfaPanel />}
      </div>
    </div>
  )
}

function MfaPanel() {
  const [enabled, setEnabled] = useState(false)
  const [setup, setSetup] = useState<any>(null)
  const [code, setCode] = useState('')
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([])
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)

  const load = () => {
    api.get<{ mfa_enabled?: boolean }>('/auth/me').then(m => setEnabled(!!m.mfa_enabled)).catch(() => {})
  }
  useEffect(load, [])

  const startSetup = async () => {
    setMsg(''); setSetup(null); setRecoveryCodes([])
    try { setSetup(await api.post('/auth/mfa/setup', {})) } catch (e: any) { setMsg(e.message) }
  }

  const enable = async () => {
    if (!code.trim()) { setMsg('请输入 6 位动态码'); return }
    setBusy(true); setMsg('')
    try {
      const r = await api.post<any>('/auth/mfa/enable', { code: code.trim() })
      setRecoveryCodes(r.recovery_codes || []); setEnabled(true); setSetup(null); setCode('')
      setMsg('MFA 已启用，请立即保存下方一次性恢复码（仅展示一次）')
    } catch (e: any) { setMsg(e.message) }
    setBusy(false)
  }

  const disable = async () => {
    if (!code.trim()) { setMsg('请输入动态码或恢复码'); return }
    setBusy(true); setMsg('')
    try {
      await api.post('/auth/mfa/disable', { code: code.trim() })
      setEnabled(false); setRecoveryCodes([]); setCode(''); setMsg('MFA 已关闭')
    } catch (e: any) { setMsg(e.message) }
    setBusy(false)
  }

  return (
    <div className="card" style={{ display: 'grid', gap: 10, maxWidth: 640 }}>
      <h3>TOTP 多因素认证：{enabled ? '已启用' : '未启用'}</h3>
      {!enabled && !setup && <button onClick={startSetup}>开始设置 MFA</button>}
      {setup && (
        <>
          <p className="hint">在身份验证器（如 Microsoft Authenticator / Google Authenticator）中添加以下密钥：</p>
          <pre style={{ whiteSpace: 'pre-wrap' }}>{setup.secret}</pre>
          <p className="hint">或使用 URI：<code>{setup.otpauth_uri}</code></p>
          <input placeholder="输入 6 位动态码完成启用" value={code} onChange={e => setCode(e.target.value)} autoComplete="one-time-code" />
          <button onClick={enable} disabled={busy}>启用 MFA</button>
        </>
      )}
      {enabled && (
        <>
          <input placeholder="关闭 MFA：输入动态码或恢复码" value={code} onChange={e => setCode(e.target.value)} />
          <button onClick={disable} disabled={busy}>关闭 MFA</button>
        </>
      )}
      {msg && <p className="hint">{msg}</p>}
      {recoveryCodes.length > 0 && (
        <div className="card">
          <h4>一次性恢复码</h4>
          <pre style={{ whiteSpace: 'pre-wrap' }}>{recoveryCodes.join('\n')}</pre>
        </div>
      )}
      <p className="hint">开启 MFA 后，登录时除密码外还需输入 6 位动态码或一次性恢复码；关键操作均写入审计日志。</p>
    </div>
  )
}

function Ocr() {
  const [result, setResult] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const upload = async (file: File) => {
    setBusy(true); setErr(''); setResult(null)
    try {
      const b64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve((reader.result as string).split(',')[1])
        reader.onerror = reject
        reader.readAsDataURL(file)
      })
      const r = await api.post<any>('/ocr/recognize-b64', { image_b64: b64, file_name: file.name })
      setResult(r)
    } catch (e: any) { setErr(e.message) }
    setBusy(false)
  }
  return (
    <>
      <div className="card">
        <input type="file" accept="image/png,image/jpeg,image/bmp" onChange={e => e.target.files?.[0] && upload(e.target.files[0])} />
        <p className="hint">跨平台 OCR（Linux Tesseract / Windows 原生）· 低置信度自动提示人工复核</p>
      </div>
      {busy && <p className="hint">识别中…</p>}
      {err && <p className="error">{err}</p>}
      {result && (
        <div className="card">
          <h3>识别结果 {result.needs_review && <span className="badge" style={{ background: '#ca8a04' }}>低置信度 · 建议人工复核</span>}</h3>
          <pre style={{ whiteSpace: 'pre-wrap' }}>{result.text || '（未识别到文字）'}</pre>
          <p className="muted">语言：{result.language} · 置信度：{result.confidence}</p>
        </div>
      )}
    </>
  )
}

function Seal() {
  const [seal, setSeal] = useState<any>(null)
  const [stamped, setStamped] = useState<string>('')
  const [verifyResult, setVerifyResult] = useState<any>(null)
  const [doc, setDoc] = useState<{ name: string; b64: string } | null>(null)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)

  const gen = async () => {
    setMsg('')
    try { setSeal(await api.post('/esign/seal/generate', {})) } catch (e: any) { setMsg(e.message) }
  }
  const pickDoc = (file: File) => {
    const reader = new FileReader()
    reader.onload = () => setDoc({ name: file.name, b64: (reader.result as string).split(',')[1] })
    reader.readAsDataURL(file)
  }
  const stamp = async () => {
    if (!doc) return
    setBusy(true); setMsg(''); setVerifyResult(null)
    try {
      const r = await api.post<any>('/esign/seal/stamp', { document_name: doc.name, document_b64: doc.b64 })
      setStamped(r.stamped_b64)
      setMsg(`已盖章并留痕（验签记录 ${r.seal_record_id}，文件哈希 ${r.verification.file_sha256.slice(0, 16)}…）`)
    } catch (e: any) { setMsg(e.message) }
    setBusy(false)
  }
  const verify = async () => {
    if (!doc) return
    setMsg('')
    try {
      const b64 = stamped || doc.b64
      setVerifyResult(await api.post('/esign/verify', { document_b64: b64 }))
    } catch (e: any) { setMsg(e.message) }
  }

  return (
    <>
      <div className="card row">
        <button onClick={gen}>生成电子公章</button>
        <input type="file" accept="image/png,image/jpeg" onChange={e => e.target.files?.[0] && pickDoc(e.target.files[0])} />
        {doc && <button onClick={stamp} disabled={busy}>{busy ? '盖章中…' : '盖章'}</button>}
        {(doc || stamped) && <button onClick={verify}>验签</button>}
      </div>
      {msg && <p className="hint">{msg}</p>}
      {seal && (
        <div className="card">
          <h3>电子公章（{seal.org_name} · {seal.seal_no}）</h3>
          <img src={`data:image/png;base64,${seal.png_base64}`} alt="seal" width={160} />
        </div>
      )}
      {stamped && (
        <div className="card">
          <h3>盖章后文件</h3>
          <img src={`data:image/png;base64,${stamped}`} alt="stamped" style={{ maxWidth: '100%' }} />
        </div>
      )}
      {verifyResult && (
        <div className="card">
          <h3>验签结果：<span className="badge" style={{ background: verifyResult.sealed ? '#16a34a' : '#b91c1c' }}>
            {verifyResult.sealed ? '已签章 · 记录匹配' : '未匹配签章记录'}</span></h3>
          <p className="muted">SHA256：{verifyResult.file_sha256}</p>
          {verifyResult.records?.map((r: any) => (
            <p key={r.id} className="muted">签署人 {r.signer} · 印章 {r.seal_no} · {r.created_at?.slice(0, 16).replace('T', ' ')}</p>
          ))}
        </div>
      )}
      <p className="hint">当前为演示样章（PIL 本地生成，带「演示样章」水印），不具法律效力；正式签章须接入持牌 CA 电子签章服务商。</p>
    </>
  )
}

import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from './api'
import { Header } from './pages'

interface NotificationItem {
  id: string
  type: string
  title: string
  body?: string
  link_url?: string
  case_id?: string
  is_read: boolean
  created_at?: string
}

const TYPE_LABEL: Record<string, string> = {
  pending_review: '待终审',
  gate_failed: '门禁未过',
  payment_succeeded: '支付成功',
  task_completed: '任务完成',
  cost_alert: '成本告警',
  drift_alert: '漂移告警',
}

const TYPE_COLOR: Record<string, string> = {
  pending_review: '#ca8a04',
  gate_failed: '#dc2626',
  payment_succeeded: '#16a34a',
  task_completed: '#2563eb',
  cost_alert: '#ea580c',
  drift_alert: '#ea580c',
}

export function Notifications() {
  const nav = useNavigate()
  const [items, setItems] = useState<NotificationItem[]>([])
  const [unreadOnly, setUnreadOnly] = useState(false)
  const [unreadCount, setUnreadCount] = useState(0)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const [canDispatch, setCanDispatch] = useState(false)

  useEffect(() => {
    api.get<{ roles?: string[] }>('/auth/me').then(m => {
      setCanDispatch((m.roles || []).some(r => ['admin', 'super_admin'].includes(r)))
    }).catch(() => {})
  }, [])

  const load = useCallback(() => {
    api.get<{ items: NotificationItem[]; unread_count: number }>(`/notifications?limit=100&unread_only=${unreadOnly}`)
      .then(d => { setItems(d.items); setUnreadCount(d.unread_count); setErr('') })
      .catch(e => setErr(e.message))
  }, [unreadOnly])

  useEffect(() => {
    load()
    const timer = setInterval(load, 30000)
    return () => clearInterval(timer)
  }, [load])

  const openItem = async (n: NotificationItem) => {
    try {
      if (!n.is_read) await api.post(`/notifications/${n.id}/read`, {})
    } catch { /* 已读失败仍可跳转 */ }
    if (n.link_url) nav(n.link_url)
    else load()
  }

  const markAll = async () => {
    try { await api.post('/notifications/read-all', {}); load() } catch (e: any) { setErr(e.message) }
  }

  const dispatchEmails = async () => {
    try {
      const r = await api.post<{ processed: number; sent: number; failed: number }>('/notifications/emails/dispatch', {})
      setMsg(`邮件队列已处理 ${r.processed} 封（成功 ${r.sent}，待重试/失败 ${r.failed}）`)
    } catch (e: any) { setErr(e.message) }
  }

  return (
    <div>
      <Header />
      <div className="page">
        <h1>通知中心 <span className="badge" style={{ background: unreadCount ? '#dc2626' : '#6b7280' }}>未读 {unreadCount}</span></h1>
        <p className="hint">覆盖待律师终审、门禁未通过、支付成功、任务完成与成本/漂移告警；每 30 秒自动刷新。</p>
        <div className="row" style={{ margin: '12px 0' }}>
          <button className="link" onClick={() => setUnreadOnly(false)} style={{ fontWeight: unreadOnly ? 400 : 700 }}>全部</button>
          <button className="link" onClick={() => setUnreadOnly(true)} style={{ fontWeight: unreadOnly ? 700 : 400 }}>仅未读</button>
          <button onClick={markAll} style={{ background: '#1e3a5f', color: '#fff', border: 'none', borderRadius: 6, padding: '6px 14px' }}>全部标为已读</button>
          {canDispatch && <button onClick={dispatchEmails} style={{ background: '#475569', color: '#fff', border: 'none', borderRadius: 6, padding: '6px 14px' }}>重试邮件队列</button>}
        </div>
        {err && <p className="error">{err}</p>}
        {msg && <p className="hint">{msg}</p>}
        {items.length === 0 && <p className="hint">暂无通知</p>}
        {items.map(n => (
          <div key={n.id} className="card" style={{ opacity: n.is_read ? 0.72 : 1, cursor: 'pointer' }} onClick={() => openItem(n)}>
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <span>
                <span className="badge" style={{ background: TYPE_COLOR[n.type] || '#475569', marginRight: 8 }}>{TYPE_LABEL[n.type] || n.type}</span>
                <b>{n.title}</b>
              </span>
              <span className="muted small">{n.is_read ? '已读' : '● 未读'} · {(n.created_at || '').slice(0, 16).replace('T', ' ')}</span>
            </div>
            {n.body && <p className="muted" style={{ marginTop: 8 }}>{n.body}</p>}
            {n.link_url && <p className="small" style={{ marginTop: 6, color: '#1e3a5f' }}>点击前往：{n.link_url}</p>}
          </div>
        ))}
      </div>
    </div>
  )
}

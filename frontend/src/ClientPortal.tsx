import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, downloadFile } from './api'
import { Header } from './pages'

interface PortalCase {
  case_id: string
  case_no: string
  title: string
  status: string
  status_label: string
  updated_at: string | null
  milestones?: { status: string; label: string; state: string }[]
  disclaimer?: string
}

interface FinalDoc {
  id: string
  title: string
  version: number
  finalized_at: string | null
  content_sha256: string
}

interface PaymentItem {
  id: string
  order_no: string
  subject: string
  amount: string
  status: string
  paid_at: string | null
  refund_amount: string | null
  created_at: string | null
}

const MILESTONE_STYLE: Record<string, { bg: string; fg: string }> = {
  done: { bg: '#dcfce7', fg: '#166534' },
  current: { bg: '#dbeafe', fg: '#1e40af' },
  blocked: { bg: '#fee2e2', fg: '#991b1b' },
  pending: { bg: '#f1f5f9', fg: '#475569' },
}

export function ClientPortal() {
  const [cases, setCases] = useState<PortalCase[]>([])
  const [bound, setBound] = useState(true)
  const [selected, setSelected] = useState<string>('')
  const [detail, setDetail] = useState<PortalCase | null>(null)
  const [docs, setDocs] = useState<FinalDoc[]>([])
  const [payments, setPayments] = useState<PaymentItem[]>([])
  const [reader, setReader] = useState<{ title: string; content: string; disclaimer: string } | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')

  const loadList = useCallback(async () => {
    setLoading(true)
    try {
      const d = await api.get<{ items: PortalCase[]; bound: boolean }>('/portal/cases')
      setCases(d.items || [])
      setBound(d.bound)
      setErr('')
      if (d.items?.length) setSelected(prev => (prev && d.items.some(c => c.case_id === prev) ? prev : d.items[0].case_id))
      else setSelected('')
    } catch (e: any) {
      setErr(e.message || '加载案件失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { loadList() }, [loadList])

  const loadDetail = useCallback(async (cid: string) => {
    if (!cid) { setDetail(null); setDocs([]); setPayments([]); return }
    setReader(null)
    try {
      const [p, d, pay] = await Promise.all([
        api.get<PortalCase>(`/portal/cases/${cid}`),
        api.get<{ items: FinalDoc[] }>(`/portal/cases/${cid}/documents`),
        api.get<{ items: PaymentItem[] }>('/portal/payments'),
      ])
      setDetail(p)
      setDocs(d.items || [])
      setPayments(pay.items || [])
      setErr('')
    } catch (e: any) {
      setErr(e.message || '加载案件详情失败')
    }
  }, [])

  useEffect(() => {
    loadDetail(selected)
  }, [selected, loadDetail])

  const reload = async () => {
    await loadList()
    if (selected) await loadDetail(selected)
  }

  const openDoc = async (id: string) => {
    try {
      const d = await api.get<{ title: string; content: string; disclaimer: string }>(`/portal/documents/${id}`)
      setReader(d)
    } catch (e: any) {
      setErr(e.message || '文书已更新，请刷新列表')
    }
  }

  return (
    <div>
      <Header />
      <main className="page">
        <h1>客户门户</h1>
        <p className="muted">查看本人案件的办理进度、律师终审文书与支付记录</p>

        {err && (
          <div className="card" role="alert" style={{ borderColor: '#fca5a5' }}>
            <p className="error">{err}</p>
            <button className="button-inline" onClick={reload}>重新加载</button>
          </div>
        )}

        {loading && <div className="card skeleton" aria-busy="true">正在加载您的案件…</div>}

        {!loading && !bound && (
          <div className="card" data-testid="portal-unbound">
            <h3>尚未开通案件绑定</h3>
            <p className="muted">当前账号还未关联客户档案。请联系您的承办律师提供本账号 ID 或注册邮箱，由律师在后台完成绑定后即可查看案件进度。</p>
          </div>
        )}

        {!loading && bound && cases.length === 0 && <p className="hint">名下暂无案件</p>}

        {cases.length > 0 && (
          <div className="row" style={{ alignItems: 'stretch', flexWrap: 'wrap', marginTop: 16, gap: 12 }}>
            <div style={{ flex: '0 0 260px', maxWidth: '100%' }} role="navigation" aria-label="我的案件">
              {cases.map(c => (
                <button
                  key={c.case_id}
                  type="button"
                  className={`card portal-case-btn${selected === c.case_id ? ' active' : ''}`}
                  style={{ width: '100%', textAlign: 'left', display: 'block', background: selected === c.case_id ? '#eff6ff' : '#fff', color: '#1f2937', cursor: 'pointer' }}
                  aria-pressed={selected === c.case_id}
                  onClick={() => setSelected(c.case_id)}
                >
                  <b>{c.case_no}</b>
                  <div>{c.title}</div>
                  <span className="badge" style={{ background: '#1e3a5f', marginTop: 6 }}>{c.status_label}</span>
                </button>
              ))}
            </div>

            <div style={{ flex: '1 1 420px', minWidth: 0 }} data-testid="portal-case-detail">
              {detail && (
                <>
                  <div className="card">
                    <h2 style={{ marginTop: 0 }}>{detail.title}</h2>
                    <p className="muted">案件编号：{detail.case_no} · 当前进度：<b>{detail.status_label}</b></p>
                    <ol className="portal-steps" aria-label="案件办理阶段">
                      {(detail.milestones || []).map(m => {
                        const st = MILESTONE_STYLE[m.state] || MILESTONE_STYLE.pending
                        return (
                          <li key={m.status} style={{ background: st.bg, color: st.fg, fontWeight: m.state === 'current' ? 700 : 400 }}>
                            {m.label}{m.state === 'done' ? ' ✓' : ''}
                          </li>
                        )
                      })}
                    </ol>
                    {detail.disclaimer && <p className="hint small">{detail.disclaimer}</p>}
                  </div>

                  <div className="card">
                    <h3>律师终审文书（{docs.length}）</h3>
                    {docs.length === 0 && <p className="muted small">暂无终审完成的文书。草稿与内部批注不对客户展示，终审通过后会自动显示在这里。</p>}
                    {docs.map(d => (
                      <div key={d.id} className="row" style={{ justifyContent: 'space-between', borderBottom: '1px solid #f0f0f0', padding: '8px 0', flexWrap: 'wrap' }}>
                        <div>
                          <b>{d.title}</b>
                          <div className="muted small">v{d.version} · {d.finalized_at?.slice(0, 16).replace('T', ' ') || ''}</div>
                        </div>
                        <div className="row">
                          <button type="button" className="button-inline" onClick={() => openDoc(d.id)}>在线查看</button>
                          <button type="button" className="button-inline secondary" onClick={() => downloadFile(`/portal/documents/${d.id}/download`, `${d.title}.txt`).catch(e => setErr(e.message))}>下载</button>
                        </div>
                      </div>
                    ))}
                    {reader && (
                      <section aria-label="终审文书预览" style={{ marginTop: 12 }}>
                        <div className="row" style={{ justifyContent: 'space-between' }}>
                          <h4>{reader.title}</h4>
                          <button type="button" className="button-inline secondary" onClick={() => setReader(null)}>收起</button>
                        </div>
                        <p className="small muted">{reader.disclaimer}</p>
                        <pre className="report">{reader.content}</pre>
                      </section>
                    )}
                  </div>
                </>
              )}

              <div className="card">
                <h3>支付记录</h3>
                {payments.length === 0 ? (
                  <p className="muted small">暂无支付记录</p>
                ) : (
                  <div style={{ overflowX: 'auto' }}>
                    <table className="table">
                      <thead><tr><th>事项</th><th>金额（元）</th><th>状态</th><th>时间</th></tr></thead>
                      <tbody>
                        {payments.map(p => (
                          <tr key={p.id}>
                            <td>{p.subject}<div className="muted small">{p.order_no}</div></td>
                            <td>{p.amount}{p.refund_amount ? <div className="small muted">已退 {p.refund_amount}</div> : null}</td>
                            <td>{p.status}</td>
                            <td className="small muted">{(p.paid_at || p.created_at || '').slice(0, 16).replace('T', ' ')}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
        <p className="hint small"><Link to="/legal">查看服务协议与隐私政策</Link></p>
      </main>
    </div>
  )
}

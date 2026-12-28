import { useEffect, useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { api, isLoggedIn } from './api'
import { CaseDetail } from './CaseDetail'
import { Cases, Header, Login, Review } from './pages'
import { Crm, Pay, Tools } from './tools'
import { Legal } from './legal'
import { AdminKb } from './admin-kb'
import { DigitalStaff } from './digital-staff'
import { Notifications } from './notifications'
import { DocWorkbench } from './doc-workbench'
import { OpsInsights } from './ops-insights'

function Queue() {
  const [items, setItems] = useState<any[]>([])
  useEffect(() => {
    api.get<{ items: any[] }>('/workbench/queue').then(q => setItems(q.items)).catch(() => {})
  }, [])
  return (
    <div>
      <Header />
      <div className="page">
        <h1>待办审批队列（{items.length}）</h1>
        {items.length === 0 && <p className="hint">队列为空</p>}
        {items.map(c => {
          const isHandoff = c.kind === 'digital_staff_handoff'
          const href = isHandoff
            ? `/digital-staff?role_code=${encodeURIComponent(c.role_code)}&session_id=${encodeURIComponent(c.session_id)}`
            : `/cases/${c.case_id}`
          return (
            <a key={c.queue_key || c.case_id} href={href} className="card row">
              <span className="badge" style={{ background: isHandoff ? '#b45309' : (c.risk_level === 'high' ? '#ea580c' : '#ca8a04') }}>
                {isHandoff ? '助理转人工' : c.risk_level}
              </span>
              <span>{c.case_no}</span>
              <span className="muted">{c.title}{isHandoff && c.handoff_reason ? ` · ${c.handoff_reason}` : ''}</span>
              <span className="muted">自 {c.awaiting_since?.slice(0, 16).replace('T', ' ')}</span>
            </a>
          )
        })}
      </div>
    </div>
  )
}

function ClientProgress() {
  const [caseId, setCaseId] = useState('')
  const [info, setInfo] = useState<any>(null)
  const [err, setErr] = useState('')
  const query = async (e: React.FormEvent) => {
    e.preventDefault(); setErr(''); setInfo(null)
    try {
      setInfo(await api.get(`/workbench/cases/${caseId}`))
    } catch (e: any) { setErr(e.message) }
  }
  const STAGE: Record<string, string> = {
    intake: '需求受理', conflict: '利益冲突核查', triage: '案件分级', analyzing: 'AI 分析中',
    drafting: '文书起草', review: '质量门禁', lawyer_review: '律师终审', delivered: '已交付', blocked: '人工处理中',
  }
  return (
    <div>
      <Header />
      <div className="page">
        <h1>案件进度查询（客户端）</h1>
        <form className="card" onSubmit={query}>
          <input placeholder="案件编号" value={caseId} onChange={e => setCaseId(e.target.value)} />
          <button>查询</button>
        </form>
        {err && <p className="error">{err}</p>}
        {info && (
          <div className="card">
            <h3>{info.title}</h3>
            <p>当前阶段：<b>{STAGE[info.status] || info.status}</b></p>
            {info.delivery && <p>交付文件已生成（编号 {info.delivery.delivery_id}），请联系承办律师获取。</p>}
            <p className="hint">【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】</p>
          </div>
        )}
      </div>
    </div>
  )
}

function Guard({ children }: { children: React.ReactNode }) {
  return isLoggedIn() ? <>{children}</> : <Navigate to="/login" replace />
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/cases" element={<Guard><Cases /></Guard>} />
        <Route path="/queue" element={<Guard><Queue /></Guard>} />
        <Route path="/cases/:caseId" element={<Guard><CaseDetail /></Guard>} />
        <Route path="/crm" element={<Guard><Crm /></Guard>} />
        <Route path="/pay" element={<Guard><Pay /></Guard>} />
        <Route path="/tools" element={<Guard><Tools /></Guard>} />
        <Route path="/progress" element={<ClientProgress />} />
        <Route path="/review" element={<Guard><Review /></Guard>} />
        <Route path="/legal" element={<Legal />} />
        <Route path="/admin/kb" element={<Guard><AdminKb /></Guard>} />
        <Route path="/digital-staff" element={<Guard><DigitalStaff /></Guard>} />
        <Route path="/notifications" element={<Guard><Notifications /></Guard>} />
        <Route path="/doc-workbench" element={<Guard><DocWorkbench /></Guard>} />
        <Route path="/ops-insights" element={<Guard><OpsInsights /></Guard>} />
        <Route path="*" element={<Navigate to={isLoggedIn() ? '/cases' : '/login'} replace />} />
      </Routes>
    </BrowserRouter>
  )
}

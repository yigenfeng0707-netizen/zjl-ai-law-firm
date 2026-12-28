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
import { EvidenceIntake } from './EvidenceIntake'
import { ClientPortal } from './ClientPortal'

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
        <Route path="/evidence" element={<Guard><EvidenceIntake /></Guard>} />
        <Route path="/cases/:caseId/evidence" element={<Guard><EvidenceIntake /></Guard>} />
        <Route path="/crm" element={<Guard><Crm /></Guard>} />
        <Route path="/pay" element={<Guard><Pay /></Guard>} />
        <Route path="/tools" element={<Guard><Tools /></Guard>} />
        <Route path="/progress" element={<Navigate to="/portal" replace />} />
        <Route path="/portal" element={<Guard><ClientPortal /></Guard>} />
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

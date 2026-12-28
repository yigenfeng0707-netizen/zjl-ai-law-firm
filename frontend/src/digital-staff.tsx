import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from './api'
import { Header } from './pages'

interface RoleInfo {
  role_code: string
  display_name: string
  description: string
  responsibilities: string[]
  boundaries: string[]
  allowed_agents: string[]
  knowledge_scopes: string[]
  prompt_id: string
  prompt_version: string
  output_disclaimer: string
  enabled: boolean
}

interface CaseItem {
  id: string
  case_no: string
  title: string
  status?: string
}

interface StaffMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  escalated?: boolean
  result?: any
  created_at?: string
}

interface HandoffItem {
  handoff_id: string
  session_id: string
  role_code: string
  case_id: string
  reason: string
}

export function DigitalStaff() {
  const [searchParams] = useSearchParams()
  const [roles, setRoles] = useState<RoleInfo[]>([])
  const [enabled, setEnabled] = useState(true)
  const [cases, setCases] = useState<CaseItem[]>([])
  const [roleCode, setRoleCode] = useState(searchParams.get('role_code') || '')
  const [caseId, setCaseId] = useState('')
  const [sessionId, setSessionId] = useState(searchParams.get('session_id') || '')
  const [sessionStatus, setSessionStatus] = useState('')
  const [handoffId, setHandoffId] = useState('')
  const [handoffStatus, setHandoffStatus] = useState('')
  const [resolutionNote, setResolutionNote] = useState('')
  const [tasks, setTasks] = useState<HandoffItem[]>([])
  const [messages, setMessages] = useState<StaffMessage[]>([])
  const [input, setInput] = useState('')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const lastSendRef = useRef<{ text: string; requestId: string } | null>(null)

  const role = roles.find(r => r.role_code === roleCode)

  const loadTasks = async () => {
    try {
      const r = await api.get<{ items: HandoffItem[] }>('/digital-staff/handoffs?status=open')
      setTasks(r.items || [])
    } catch {
      // 无 case:approve 权限的内部人员只使用自己的工作会话
      setTasks([])
    }
  }

  const openSession = async (nextRole: string, sid: string) => {
    const s = await api.get<any>(`/digital-staff/${nextRole}/sessions/${sid}`)
    setRoleCode(nextRole)
    setCaseId(s.case_id || '')
    setSessionId(sid)
    setSessionStatus(s.status || '')
    setHandoffId(s.handoff_id || '')
    setHandoffStatus(s.handoff_status || '')
    setMessages(s.messages || [])
    setResolutionNote('')
  }

  const load = async () => {
    setMsg('')
    try {
      const r = await api.get<{ enabled: boolean; roles: RoleInfo[] }>('/digital-staff')
      setEnabled(r.enabled)
      setRoles(r.roles || [])
      if (r.roles?.length) setRoleCode(prev => prev || r.roles[0].role_code)
    } catch (e: any) { setMsg(e.message) }
    try {
      const c = await api.get<{ items: CaseItem[] }>('/cases')
      setCases(c.items || [])
      if (c.items?.length) setCaseId(prev => prev || c.items[0].id)
    } catch { /* 无案件时由用户先建案 */ }
  }

  useEffect(() => {
    const init = async () => {
      await load()
      loadTasks()
      const qRole = searchParams.get('role_code')
      const qSession = searchParams.get('session_id')
      if (qRole && qSession) {
        try {
          await openSession(qRole, qSession)
          setMsg('已载入转人工会话，请查看上下文后处理结案')
        } catch (e: any) {
          setMsg(e.message)
        }
      }
    }
    init()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const resetSession = () => {
    setSessionId(''); setSessionStatus(''); setMessages([]); setInput(''); setMsg('')
    setHandoffId(''); setHandoffStatus(''); setResolutionNote('')
    lastSendRef.current = null
  }

  const startSession = async () => {
    if (!roleCode || !caseId) { setMsg('请先选择角色和案件'); return }
    setBusy(true); setMsg('')
    try {
      const s = await api.post<any>(`/digital-staff/${roleCode}/sessions`, { case_id: caseId })
      setSessionId(s.session_id); setSessionStatus(s.status); setMessages([])
      setHandoffId(''); setHandoffStatus(''); setResolutionNote('')
      setMsg('会话已创建，请描述本次需要助理协助的任务')
    } catch (e: any) { setMsg(e.message) }
    setBusy(false)
  }

  const send = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!sessionId) { setMsg('请先创建会话'); return }
    if (sessionStatus !== 'active') { setMsg('会话已转人工，请由具权限律师在待办中处理或新建会话'); return }
    if (input.trim().length < 2) { setMsg('请输入至少 2 个字'); return }
    const text = input.trim()
    if (!lastSendRef.current || lastSendRef.current.text !== text) {
      lastSendRef.current = { text, requestId: crypto.randomUUID() }
    }
    const requestId = lastSendRef.current.requestId
    setBusy(true); setMsg(''); setInput('')
    setMessages(m => [...m, { id: `local-u-${Date.now()}`, role: 'user', content: text }])
    try {
      const r = await api.post<any>(`/digital-staff/${roleCode}/chat`, { session_id: sessionId, message: text, request_id: requestId })
      setMessages(m => [...m, {
        id: `local-a-${Date.now()}`,
        role: 'assistant',
        content: r.reply,
        escalated: r.escalated,
        result: r,
        created_at: new Date().toISOString(),
      }])
      setSessionStatus(r.session_status || 'active')
      if (r.handoff_id) { setHandoffId(r.handoff_id); setHandoffStatus('open'); loadTasks() }
      lastSendRef.current = null
    } catch (e: any) { setMsg(`${e.message}（重试将复用本次请求幂等键）`) }
    setBusy(false)
  }

  const handoff = async () => {
    if (!sessionId) return
    setBusy(true); setMsg('')
    try {
      const r = await api.post<any>(`/digital-staff/${roleCode}/sessions/${sessionId}/handoff`, { reason: '律师主动接管' })
      setSessionStatus(r.status)
      setHandoffId(r.handoff_id || '')
      setHandoffStatus('open')
      setMsg('已生成律师接管待办并进入待办审批队列')
      loadTasks()
    } catch (e: any) { setMsg(e.message) }
    setBusy(false)
  }

  const resolveTask = async () => {
    if (!handoffId) return
    setBusy(true); setMsg('')
    try {
      const r = await api.post<any>(`/digital-staff/handoffs/${handoffId}/resolve`, {
        note: resolutionNote.trim() || '已人工接管并完成核查',
      })
      setHandoffStatus(r.status)
      setSessionStatus(r.session_status || 'closed')
      setTasks(ts => ts.filter(t => t.handoff_id !== handoffId))
      setMsg('人工接管待办已结案，会话已关闭')
    } catch (e: any) { setMsg(e.message) }
    setBusy(false)
  }

  return (
    <div>
      <Header />
      <div className="page">
        <h1>AI 律师助理 <span className="muted">（数字员工 · 内部辅助，不替代律师终审）</span></h1>
        {!enabled && <p className="error">数字员工功能当前已停用。</p>}
        {msg && <p className="hint">{msg}</p>}

        {tasks.length > 0 && (
          <div className="card" style={{ marginBottom: 16, borderLeft: '4px solid #b45309' }}>
            <h3 style={{ marginTop: 0 }}>待我处理的助理接管待办（{tasks.length}）</h3>
            {tasks.map(t => (
              <div key={t.handoff_id} className="row" style={{ justifyContent: 'space-between', alignItems: 'center', padding: '6px 0' }}>
                <span className="muted">{t.role_code} · 案件 {t.case_id.slice(0, 16)}… · {t.reason}</span>
                <button className="link" disabled={busy} onClick={() => openSession(t.role_code, t.session_id)}>处理会话</button>
              </div>
            ))}
          </div>
        )}

        <div className="card row" style={{ gap: 10, alignItems: 'center', marginBottom: 16 }}>
          <label>角色</label>
          <select value={roleCode} onChange={e => { setRoleCode(e.target.value); resetSession() }}>
            {roles.map(r => <option key={r.role_code} value={r.role_code}>{r.display_name}</option>)}
          </select>
          <label>关联案件</label>
          <select value={caseId} onChange={e => { setCaseId(e.target.value); resetSession() }}>
            <option value="">请选择案件</option>
            {cases.map(c => <option key={c.id} value={c.id}>{c.case_no} · {c.title}</option>)}
          </select>
          <button onClick={startSession} disabled={busy || !enabled}>新建会话</button>
          {sessionId && <span className="badge" style={{ background: sessionStatus === 'active' ? '#16a34a' : '#b45309' }}>
            {sessionStatus === 'active' ? '会话进行中' : sessionStatus === 'closed' ? '已人工结案' : '已转人工'}
          </span>}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 12, marginBottom: 16 }}>
          {roles.map(r => (
            <div
              key={r.role_code}
              className="card"
              style={{ cursor: 'pointer', borderLeft: r.role_code === roleCode ? '4px solid #2563eb' : '4px solid transparent' }}
              onClick={() => { setRoleCode(r.role_code); resetSession() }}
            >
              <h3 style={{ margin: '0 0 6px' }}>{r.display_name}</h3>
              <p className="muted" style={{ fontSize: 13 }}>{r.description}</p>
              <p className="hint" style={{ margin: '6px 0' }}>边界：{r.boundaries.join('；')}</p>
              <p className="muted" style={{ fontSize: 12 }}>prompt {r.prompt_id} v{r.prompt_version}</p>
            </div>
          ))}
        </div>

        {role && (
          <div className="card" style={{ marginBottom: 16 }}>
            <h3>{role.display_name} · 职责与边界</h3>
            <p><b>职责：</b>{role.responsibilities.join('、')}</p>
            <p><b>禁止：</b>{role.boundaries.join('；')}</p>
            <p className="muted">允许调用：{role.allowed_agents.join('、')} · 知识范围：{role.knowledge_scopes.join('、')}</p>
            <p className="hint">{role.output_disclaimer}</p>
          </div>
        )}

        {sessionId && (
          <div className="card">
            <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
              <h3 style={{ margin: 0 }}>会话记录 <span className="muted">（{sessionId.slice(0, 16)}…）</span></h3>
              {sessionStatus === 'active' && <button className="link" onClick={handoff} disabled={busy}>转人工接管</button>}
            </div>
            <div style={{ display: 'grid', gap: 10, marginTop: 12 }}>
              {messages.length === 0 && <p className="hint">暂无消息，输入任务开始对话。</p>}
              {messages.map(m => (
                <div key={m.id} className="card" style={{ borderLeft: m.role === 'user' ? '3px solid #64748b' : '3px solid #2563eb' }}>
                  <div className="row" style={{ gap: 8, alignItems: 'center' }}>
                    <b>{m.role === 'user' ? '我' : (role?.display_name || 'AI 助理')}</b>
                    {m.role === 'assistant' && m.escalated && <span className="badge" style={{ background: '#b45309' }}>已转人工</span>}
                  </div>
                  <pre style={{ whiteSpace: 'pre-wrap', margin: '8px 0 0', fontFamily: 'inherit' }}>{m.content}</pre>
                  {m.role === 'assistant' && m.result && (
                    <>
                      {m.result.escalation_reason && <p className="error">转人工原因：{m.result.escalation_reason}</p>}
                      {Array.isArray(m.result.citations) && m.result.citations.length > 0 && (
                        <details style={{ marginTop: 8 }}>
                          <summary>引用与溯源（{m.result.citations.length} 条）</summary>
                          <ul>
                            {m.result.citations.map((c: any, idx: number) => (
                              <li key={idx} className="muted" style={{ fontSize: 12 }}>
                                {c.source_type}:{c.source_id} · {(c.chunk_text || '').slice(0, 160)}
                              </li>
                            ))}
                          </ul>
                        </details>
                      )}
                      <details style={{ marginTop: 8 }}>
                        <summary>结构化结果与执行元数据</summary>
                        <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>{JSON.stringify(m.result.results, null, 2)}</pre>
                        <p className="muted" style={{ fontSize: 12 }}>
                          prompt {m.result.prompt_id} v{m.result.prompt_version}
                        </p>
                      </details>
                    </>
                  )}
                </div>
              ))}
            </div>
            {sessionStatus === 'active' && (
              <form onSubmit={send} style={{ display: 'grid', gap: 8, marginTop: 12 }}>
                <textarea
                  placeholder="描述本次需要助理协助的任务（不要输入未脱敏的涉密材料）"
                  value={input}
                  onChange={e => setInput(e.target.value)}
                  rows={3}
                />
                <div className="row">
                  <button disabled={busy}>{busy ? '处理中…' : '发送'}</button>
                  <span className="hint">所有输出均需执业律师复核；身份证号/银行卡号、强制人工或高风险场景会在调用模型前拦截。</span>
                </div>
              </form>
            )}
            {sessionStatus === 'handed_off' && (
              <div className="card" style={{ marginTop: 12 }}>
                <p className="hint" style={{ marginTop: 0 }}>接管待办 {handoffId} · 由该案具终审权的执业律师处理，不触发案件自动交付。</p>
                {handoffStatus !== 'resolved' ? (
                  <div className="row" style={{ gap: 8 }}>
                    <input
                      style={{ flex: 1 }}
                      placeholder="填写人工处理结论或后续安排（可选）"
                      value={resolutionNote}
                      onChange={e => setResolutionNote(e.target.value)}
                    />
                    <button className="link" disabled={busy} onClick={resolveTask}>完成人工处理并结案</button>
                  </div>
                ) : <p className="hint">该接管待办已结案。</p>}
              </div>
            )}
            {sessionStatus === 'closed' && <p className="hint">会话已由律师人工处理结案，如需继续请新建会话。</p>}
          </div>
        )}
        <p className="hint">【AI 生成】本页面内容由 AI 律师助理辅助生成，仅供内部参考，无法律效力，须经执业律师终审确认。</p>
      </div>
    </div>
  )
}

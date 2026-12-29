import { useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api } from './api'
import { Header } from './pages'

interface Detail {
  case_id: string
  case_no: string
  title: string
  status: string
  risk_level: string
  force_manual: boolean
  agents: Record<string, any>
  delivery: any
  content_sha256?: string
}

const RISK_COLOR: Record<string, string> = {
  critical: '#b91c1c', high: '#ea580c', medium: '#ca8a04', low: '#16a34a',
}

function Timeline({ facts }: { facts: any[] }) {
  if (!facts?.length) return <p className="hint">无事实记录</p>
  return (
    <ul className="timeline">
      {facts.map((f: any, i: number) => (
        <li key={f.id || i}>
          <b>{f.time || '时间待补'}</b> — {f.action}
          {f.evidence_quote && <span className="muted">（出处：{f.evidence_quote.slice(0, 40)}）</span>}
        </li>
      ))}
    </ul>
  )
}

function Risks({ risks }: { risks: any[] }) {
  if (!risks?.length) return <p className="hint">无风险记录</p>
  return (
    <table className="table">
      <thead><tr><th>等级</th><th>风险</th><th>建议</th><th>依据</th></tr></thead>
      <tbody>
        {risks.map((r: any, i: number) => (
          <tr key={i}>
            <td><span className="badge" style={{ background: RISK_COLOR[r.severity] }}>{r.severity}</span></td>
            <td>{r.name}</td>
            <td>{(r.suggestion || '').slice(0, 80)}</td>
            <td className="muted">{(r.law_ref || '').slice(0, 40)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function Citations({ research }: { research: any }) {
  const report = research?.report || ''
  const citations = research?.citations || []
  if (!report) return <p className="hint">无检索报告</p>
  return (
    <div>
      <pre className="report">{report}</pre>
      <h4>溯源</h4>
      <ol className="muted small">
        {citations.map((c: any, i: number) => (
          <li key={i}>[{i + 1}] {c.chunk_text?.slice(0, 60)}（{c.source_type}:{c.source_id}）</li>
        ))}
      </ol>
    </div>
  )
}

function Draft({ draft }: { draft: any }) {
  if (!draft?.content) return <p className="hint">无草稿</p>
  return (
    <div>
      <p className="hint">【AI生成】本内容由人工智能辅助生成，须经执业律师终审后对外生效。</p>
      <pre className="report">{draft.content}</pre>
    </div>
  )
}

function Gate({ gate }: { gate: any }) {
  if (!gate?.checks) return <p className="hint">无门禁报告</p>
  return (
    <table className="table">
      <thead><tr><th>门禁</th><th>名称</th><th>结果</th><th>说明</th></tr></thead>
      <tbody>
        {gate.checks.map((c: any) => (
          <tr key={c.gate}>
            <td>{c.gate}</td><td>{c.name}</td>
            <td>{c.passed ? '✅' : '❌'}</td>
            <td className="muted">{c.detail?.slice(0, 80)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export function CaseDetail() {
  const { caseId } = useParams()
  const [d, setD] = useState<Detail | null>(null)
  const [err, setErr] = useState('')
  const [action, setAction] = useState<'approved' | 'rejected'>('approved')
  const [comments, setComments] = useState('')
  const [msg, setMsg] = useState('')
  const [tab, setTab] = useState<'facts' | 'risks' | 'research' | 'draft' | 'gate'>('facts')

  useEffect(() => {
    api.get<Detail>(`/workbench/cases/${caseId}`).then(setD).catch(e => setErr(e.message))
  }, [caseId])

  const approve = async () => {
    setErr('')
    if (action === 'rejected' && !comments.trim()) { setMsg('驳回必须填写批注'); return }
    try {
      const body: Record<string, string> = { action, comments }
      if (action === 'approved' && d?.content_sha256) body.expected_content_sha256 = d.content_sha256
      const b = await api.post(`/workbench/cases/${caseId}/approve`, body)
      const warn = b.warnings?.length ? `（提示：${b.warnings.join('；')}）` : ''
      setMsg((b.delivered ? `✅ 已批准并交付（${b.delivery_id}），案件状态：${b.case_status}` : `已记录：${b.action}`) + warn)
      const fresh = await api.get<Detail>(`/workbench/cases/${caseId}`)
      setD(fresh)
    } catch (e: any) { setErr(e.message) }
  }

  if (err) return <div><Header /><p className="error center">{err}</p></div>
  if (!d) return <div><Header /><p className="hint center">加载中…</p></div>

  const canApprove = !d.delivery // 已交付则不再显示审批

  return (
    <div>
      <Header />
      <div className="page">
        <h1>{d.title} <span className="badge" style={{ background: RISK_COLOR[d.risk_level] }}>{d.risk_level}</span></h1>
        <p className="muted">{d.case_no} · 状态 {d.status}{d.force_manual && ' · 强制人工业务'}</p>

        {canApprove && (
          <div className="card approve">
            <h3>律师终审</h3>
            <select value={action} onChange={e => setAction(e.target.value as any)}>
              <option value="approved">通过</option>
              <option value="rejected">驳回</option>
            </select>
            <textarea rows={3} placeholder={action === 'rejected' ? '批注（必填）' : '批注（可选）'}
              value={comments} onChange={e => setComments(e.target.value)} />
            <button onClick={approve}>提交终审</button>
            {msg && <p className="hint">{msg}</p>}
          </div>
        )}
        {d.delivery && <p className="hint">已交付：{d.delivery.delivery_id}（终审人 {d.delivery.reviewer_id}）</p>}

        <div className="row" style={{ margin: '8px 0 12px', flexWrap: 'wrap' }}>
          <a href={`/doc-workbench?case_id=${d.case_id}`} style={{ background: '#1e3a5f', color: '#fff', padding: '6px 14px', borderRadius: 6, textDecoration: 'none', fontSize: 13 }}>进入文书工作台</a>
          <a href={`/cases/${d.case_id}/evidence`} style={{ background: '#166534', color: '#fff', padding: '6px 14px', borderRadius: 6, textDecoration: 'none', fontSize: 13 }}>材料上传入卷</a>
          <span className="muted small">改稿 / 批注 / 终审哈希绑定 / PDF与图片 OCR 入卷</span>
        </div>
        <div className="tabs">
          {([['facts', '事实时间轴'], ['risks', '风险清单'], ['research', '检索与溯源'], ['draft', 'AI 草稿'], ['gate', '门禁报告']] as const).map(([k, label]) => (
            <button key={k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>{label}</button>
          ))}
        </div>
        <div className="card">
          {tab === 'facts' && <Timeline facts={d.agents.FactAgent?.facts || []} />}
          {tab === 'risks' && <Risks risks={d.agents.RiskAgent?.risks || []} />}
          {tab === 'research' && <Citations research={d.agents.ResearchAgent} />}
          {tab === 'draft' && <Draft draft={d.agents.DraftAgent} />}
          {tab === 'gate' && <Gate gate={d.agents.QAGateAgent} />}
        </div>
      </div>
    </div>
  )
}

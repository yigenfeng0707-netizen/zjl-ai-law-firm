import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, ApiError, downloadFile } from './api'
import { Header } from './pages'

interface Workspace {
  id: string
  case_id: string
  title: string
  doc_type: string
  content: string
  version: number
  content_sha256: string
  status: string
  final_version_id?: string
  final_content_sha256?: string
  final_binding_valid: boolean
  open_annotations: number
  pending_suggestions: number
  updated_at?: string
}

interface VersionItem { id: string; version: number; content_sha256: string; note?: string; created_at?: string }
interface Annotation { id: string; version: number; quote?: string; body: string; status: string }
interface Suggestion { id: string; base_version: number; anchor_text: string; suggestion_text: string; reason?: string; status: string }

export function DocWorkbench() {
  const [params] = useSearchParams()
  const caseId = params.get('case_id') || ''
  const initialWs = params.get('ws_id') || ''

  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [ws, setWs] = useState<Workspace | null>(null)
  const [editText, setEditText] = useState('')
  const [versions, setVersions] = useState<VersionItem[]>([])
  const [annotations, setAnnotations] = useState<Annotation[]>([])
  const [suggestions, setSuggestions] = useState<Suggestion[]>([])
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')

  // 新建工作稿
  const [newTitle, setNewTitle] = useState('')
  const [newContent, setNewContent] = useState('')

  // 批注/建议表单
  const [quote, setQuote] = useState('')
  const [annoBody, setAnnoBody] = useState('')
  const [sugAnchor, setSugAnchor] = useState('')
  const [sugText, setSugText] = useState('')
  const [sugReason, setSugReason] = useState('')

  // diff 与终审
  const [fromV, setFromV] = useState(1)
  const [toV, setToV] = useState(1)
  const [diffLines, setDiffLines] = useState<{ op: string; text: string }[]>([])
  const [confirmFinal, setConfirmFinal] = useState(false)
  const [comments, setComments] = useState('')

  const loadWorkspaceDetail = useCallback(async (id: string) => {
    try {
      const w = await api.get<Workspace>(`/doc-workbench/workspaces/${id}`)
      setWs(w)
      setEditText(w.content)
      setFromV(Math.max(1, w.version - 1))
      setToV(w.version)
      const [v, a, s] = await Promise.all([
        api.get<{ items: VersionItem[] }>(`/doc-workbench/workspaces/${id}/versions`),
        api.get<{ items: Annotation[] }>(`/doc-workbench/workspaces/${id}/annotations`),
        api.get<{ items: Suggestion[] }>(`/doc-workbench/workspaces/${id}/suggestions`),
      ])
      setVersions(v.items)
      setAnnotations(a.items)
      setSuggestions(s.items)
      setErr('')
    } catch (e: any) { setErr(e.message) }
  }, [])

  const loadList = useCallback(async () => {
    if (!caseId) return
    try {
      const d = await api.get<{ items: Workspace[] }>(`/doc-workbench/cases/${caseId}/workspaces`)
      setWorkspaces(d.items)
      const pick = initialWs && d.items.some(x => x.id === initialWs) ? initialWs : d.items[0]?.id
      if (pick) loadWorkspaceDetail(pick)
    } catch (e: any) { setErr(e.message) }
  }, [caseId, initialWs, loadWorkspaceDetail])

  useEffect(() => { loadList() }, [loadList])

  const createWs = async () => {
    if (!newTitle.trim()) { setErr('请输入文书标题'); return }
    try {
      const w = await api.post<Workspace>(`/doc-workbench/cases/${caseId}/workspaces`, {
        title: newTitle.trim(), content: newContent, from_case_draft: !newContent.trim(),
      })
      setNewTitle(''); setNewContent('')
      await loadList()
      await loadWorkspaceDetail(w.id)
      setMsg(`已创建工作稿《${w.title}》（v1，可从案件 AI 草稿初始化）`)
    } catch (e: any) { setErr(e.message) }
  }

  const saveEdit = async () => {
    if (!ws) return
    setErr(''); setMsg('')
    try {
      const w = await api.put<Workspace>(`/doc-workbench/workspaces/${ws.id}`, {
        content: editText, base_version: ws.version, note: '在线编辑',
      })
      await loadWorkspaceDetail(w.id)
      setMsg(`已保存为 v${w.version}`)
    } catch (e: any) {
      if (e instanceof ApiError && e.code === 'VERSION_CONFLICT') {
        setErr('版本冲突：他人已保存新版本。已为你刷新最新稿，请核对后再保存。')
        await loadWorkspaceDetail(ws.id)
      } else setErr(e.message)
    }
  }

  const addAnnotation = async () => {
    if (!ws || !annoBody.trim()) { setErr('请填写批注内容'); return }
    try {
      await api.post(`/doc-workbench/workspaces/${ws.id}/annotations`, { quote: quote.trim() || undefined, body: annoBody.trim(), base_version: ws.version })
      setQuote(''); setAnnoBody('')
      await loadWorkspaceDetail(ws.id)
    } catch (e: any) { setErr(e.message) }
  }

  const addSuggestion = async () => {
    if (!ws || !sugAnchor.trim() || !sugText.trim()) { setErr('建议需填写原文片段与替换文本'); return }
    try {
      await api.post(`/doc-workbench/workspaces/${ws.id}/suggestions`, {
        anchor_text: sugAnchor.trim(), suggestion_text: sugText, reason: sugReason, source: 'ai',
      })
      setSugAnchor(''); setSugText(''); setSugReason('')
      await loadWorkspaceDetail(ws.id)
    } catch (e: any) { setErr(e.message) }
  }

  const decideSuggestion = async (s: Suggestion, decision: 'accepted' | 'rejected') => {
    if (!ws) return
    setErr('')
    try {
      await api.post(`/doc-workbench/suggestions/${s.id}/decision`, { decision, base_version: ws.version })
      await loadWorkspaceDetail(ws.id)
    } catch (e: any) {
      setErr(e.message)
      if (e instanceof ApiError && e.status === 409) await loadWorkspaceDetail(ws.id)
    }
  }

  const runDiff = async () => {
    if (!ws) return
    try {
      const r = await api.get<{ lines: { op: string; text: string }[] }>(`/doc-workbench/workspaces/${ws.id}/diff?from_version=${fromV}&to_version=${toV}`)
      setDiffLines(r.lines)
    } catch (e: any) { setErr(e.message) }
  }

  const finalize = async () => {
    if (!ws) return
    try {
      const w = await api.post<Workspace>(`/doc-workbench/workspaces/${ws.id}/finalize`, {
        base_version: ws.version, confirm: confirmFinal, comments,
      })
      setWs(w); setConfirmFinal(false)
      setMsg(`终审完成：绑定版本哈希 ${w.final_content_sha256?.slice(0, 16)}…`)
      await loadWorkspaceDetail(w.id)
    } catch (e: any) { setErr(e.message) }
  }

  return (
    <div>
      <Header />
      <div className="page" style={{ maxWidth: 1200 }}>
        <h1>文书工作台</h1>
        {!caseId && <p className="hint">请从案件详情页点击「进入文书工作台」进入，或访问 <code>/doc-workbench?case_id=案件ID</code>。</p>}
        {caseId && <p className="muted">案件 ID：{caseId} · 案件列表 <a href={`/cases/${caseId}`} style={{ color: '#1e3a5f' }}>返回案件详情</a></p>}
        {err && <p className="error">{err}</p>}
        {msg && <p className="hint" style={{ color: '#166534' }}>{msg}</p>}

        {caseId && (
          <div className="card">
            <h3>新建文书工作稿（留空正文则自动载入案件 AI 草稿）</h3>
            <div className="row">
              <input placeholder="文书标题（如：民事起诉状修订稿）" value={newTitle} onChange={e => setNewTitle(e.target.value)} />
            </div>
            <textarea rows={3} placeholder="初始正文（可选；留空自动取 DraftAgent 草稿）" value={newContent} onChange={e => setNewContent(e.target.value)} />
            <button onClick={createWs}>新建工作稿</button>

            <h4>已有工作稿</h4>
            {workspaces.length === 0 && <p className="hint">尚无工作稿</p>}
            <div className="row" style={{ flexWrap: 'wrap' }}>
              {workspaces.map(w => (
                <button key={w.id} onClick={() => loadWorkspaceDetail(w.id)} style={{ background: ws?.id === w.id ? '#2c5282' : '#64748b' }}>
                  {w.title}（v{w.version}·{w.status === 'finalized' ? '已终审' : '草稿'}）
                </button>
              ))}
            </div>
          </div>
        )}

        {ws && (
          <>
            <div className="tabs">
              <span className="badge" style={{ background: ws.final_binding_valid ? '#16a34a' : '#ca8a04' }}>
                {ws.final_binding_valid ? '终审哈希绑定有效' : `草稿版本 v${ws.version}`}
              </span>
              <span className="muted small">SHA-256：{ws.content_sha256.slice(0, 20)}… · 未解决批注 {ws.open_annotations} · 待处理建议 {ws.pending_suggestions}</span>
            </div>

            <div className="card">
              <h3>在线编辑（乐观锁 v{ws.version}）</h3>
              <p className="hint">【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】</p>
              <textarea rows={14} value={editText} onChange={e => setEditText(e.target.value)} />
              <div className="row">
                <button onClick={saveEdit}>保存改稿</button>
                <button onClick={() => { setEditText(ws.content); setMsg('已放弃未保存修改') }} style={{ background: '#64748b' }}>还原为当前版本</button>
                <button onClick={() => downloadFile(`/doc-workbench/workspaces/${ws.id}/export`).catch(e => setErr(e.message))}>导出当前稿</button>
                {ws.final_version_id && ws.final_content_sha256 && (
                  <button onClick={() => downloadFile(`/doc-workbench/workspaces/${ws.id}/export?version_num=${versions.find(v => v.content_sha256 === ws.final_content_sha256)?.version || ws.version}`).catch(e => setErr(e.message))} style={{ background: '#15803d' }}>导出终审版本</button>
                )}
              </div>
            </div>

            <div className="card">
              <h3>版本对比</h3>
              <div className="row">
                <select value={fromV} onChange={e => setFromV(Number(e.target.value))}>
                  {versions.map(v => <option key={v.id} value={v.version}>从 v{v.version}</option>)}
                </select>
                <select value={toV} onChange={e => setToV(Number(e.target.value))}>
                  {versions.map(v => <option key={v.id} value={v.version}>到 v{v.version}</option>)}
                </select>
                <button onClick={runDiff}>生成 diff</button>
              </div>
              <ul className="timeline" style={{ marginTop: 8 }}>
                {versions.map(v => <li key={v.id}><b>v{v.version}</b> {v.note || ''} <span className="muted small">{v.content_sha256.slice(0, 12)}… {(v.created_at || '').slice(0, 16).replace('T', ' ')}</span></li>)}
              </ul>
              {diffLines.length > 0 && (
                <pre className="report" style={{ marginTop: 10 }}>
                  {diffLines.map((l, i) => (
                    <div key={i} style={{ background: l.op === 'add' ? '#dcfce7' : l.op === 'del' ? '#fee2e2' : 'transparent', color: l.op === 'add' ? '#166534' : l.op === 'del' ? '#991b1b' : '#374151' }}>
                      {l.op === 'add' ? '+ ' : l.op === 'del' ? '- ' : '  '}{l.text}
                    </div>
                  ))}
                </pre>
              )}
            </div>

            <div className="card">
              <h3>批注（{annotations.length}）</h3>
              <input placeholder="锚定原文片段（可选，需在正文中出现）" value={quote} onChange={e => setQuote(e.target.value)} />
              <textarea rows={2} placeholder="批注内容" value={annoBody} onChange={e => setAnnoBody(e.target.value)} />
              <button onClick={addAnnotation}>添加批注</button>
              {annotations.map(a => (
                <div key={a.id} className="row" style={{ borderBottom: '1px solid #f0f0f0', padding: '8px 0' }}>
                  <span className="badge" style={{ background: a.status === 'resolved' ? '#16a34a' : '#ca8a04' }}>{a.status === 'resolved' ? '已解决' : '待处理'}</span>
                  <span className="muted small">v{a.version}</span>
                  <span>{a.quote ? `「${a.quote.slice(0, 30)}」` : ''} {a.body}</span>
                  <button className="link" onClick={() => api.post(`/doc-workbench/annotations/${a.id}/status`, { status: a.status === 'resolved' ? 'open' : 'resolved' }).then(() => loadWorkspaceDetail(ws.id))}>
                    {a.status === 'resolved' ? '重开' : '标为已解决'}
                  </button>
                </div>
              ))}
            </div>

            <div className="card">
              <h3>AI 修改建议（逐条采纳 / 拒绝）</h3>
              <input placeholder="原文片段（采纳时精确替换）" value={sugAnchor} onChange={e => setSugAnchor(e.target.value)} />
              <textarea rows={2} placeholder="建议替换为的文本" value={sugText} onChange={e => setSugText(e.target.value)} />
              <input placeholder="修改理由（如：引用法条已修订/当事人金额核对）" value={sugReason} onChange={e => setSugReason(e.target.value)} />
              <button onClick={addSuggestion}>登记 AI 建议</button>
              {suggestions.map(s => (
                <div key={s.id} className="card" style={{ background: '#f9fafb', marginTop: 10 }}>
                  <div className="row">
                    <span className="badge" style={{ background: s.status === 'pending' ? '#ca8a04' : s.status === 'accepted' ? '#16a34a' : '#64748b' }}>
                      {s.status === 'pending' ? '待处理' : s.status === 'accepted' ? '已采纳' : '已拒绝'}
                    </span>
                    <span className="small muted">基于 v{s.base_version}</span>
                  </div>
                  <p style={{ marginTop: 6 }}>原文：<del>{s.anchor_text}</del> → 建议：<b>{s.suggestion_text}</b></p>
                  {s.reason && <p className="muted small">理由：{s.reason}</p>}
                  {s.status === 'pending' && (
                    <div className="row" style={{ marginTop: 6 }}>
                      <button onClick={() => decideSuggestion(s, 'accepted')}>采纳</button>
                      <button onClick={() => decideSuggestion(s, 'rejected')} style={{ background: '#64748b' }}>拒绝</button>
                    </div>
                  )}
                </div>
              ))}
            </div>

            <div className="card">
              <h3>律师终审（绑定版本哈希）</h3>
              <p className="muted small">终审将锁定当前 v{ws.version} 的正文哈希（{ws.content_sha256.slice(0, 24)}…）。终审后再修改正文会回到草稿状态，需重新终审。仅限持证律师（case:approve）。</p>
              <textarea rows={2} placeholder="终审意见（可选）" value={comments} onChange={e => setComments(e.target.value)} />
              <label className="row" style={{ margin: '8px 0' }}>
                <input type="checkbox" style={{ width: 'auto' }} checked={confirmFinal} onChange={e => setConfirmFinal(e.target.checked)} />
                <span>我已核对文书内容与引用依据，确认对当前版本终审</span>
              </label>
              <button disabled={!confirmFinal} onClick={finalize}>确认终审并绑定哈希</button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

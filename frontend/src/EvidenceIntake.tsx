import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, downloadFile, uploadFile } from './api'
import { Header } from './pages'

interface EvidenceItem {
  id: string
  case_id: string
  document_id: string
  filename: string
  title: string
  evidence_type: string
  status: string
  status_label: string
  progress: number
  confidence: number | null
  needs_review: boolean
  structured: {
    category?: string
    dates?: string[]
    amounts?: string[]
    case_numbers?: string[]
    party_roles_present?: string[]
  }
  ocr_provider: string | null
  error_message: string | null
  attempts: number
  ocr_preview: string | null
}

const EVIDENCE_TYPES = ['合同协议', '债权凭证', '票据凭证', '裁判文书', '电子数据', '书证材料']
const STATUS_COLOR: Record<string, string> = {
  completed: '#15803d',
  needs_review: '#b45309',
  failed: '#b91c1c',
  processing: '#1d4ed8',
  pending: '#64748b',
}

export function EvidenceIntake() {
  const params = useParams<{ caseId?: string }>()
  const nav = useNavigate()
  const caseId = params.caseId || ''
  const [cases, setCases] = useState<any[]>([])
  const [items, setItems] = useState<EvidenceItem[]>([])
  const [file, setFile] = useState<File | null>(null)
  const [title, setTitle] = useState('')
  const [evType, setEvType] = useState('')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    if (!params.caseId) {
      api.get<{ items: any[] }>('/cases?limit=100')
        .then(d => setCases(d.items || []))
        .catch(() => setCases([]))
    }
  }, [params.caseId])

  const loadEvidence = useCallback(async (cid: string, quiet = false) => {
    if (!cid) return
    if (!quiet) setLoading(true)
    try {
      const d = await api.get<{ items: EvidenceItem[] }>(`/cases/${cid}/evidence`)
      setItems(d.items || [])
      setErr('')
    } catch (e: any) {
      setErr(e.message || '加载失败')
    } finally {
      if (!quiet) setLoading(false)
    }
  }, [])

  useEffect(() => {
    setItems([])
    setErr('')
    if (caseId) loadEvidence(caseId)
  }, [caseId, loadEvidence])

  // 处理中自动轮询进度（2.5s）
  useEffect(() => {
    const active = items.some(x => x.status === 'pending' || x.status === 'processing')
    if (!active || !caseId) return
    const t = setTimeout(() => loadEvidence(caseId, true), 2500)
    return () => clearTimeout(t)
  }, [items, caseId, loadEvidence])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErr('')
    setNotice('')
    if (!caseId) { setErr('请先选择案件'); return }
    if (!file) { setErr('请选择 PDF 或图片文件'); return }
    setBusy(true)
    try {
      const form = new FormData()
      form.append('file', file)
      if (title.trim()) form.append('title', title.trim())
      if (evType) form.append('evidence_type', evType)
      const r = await uploadFile<EvidenceItem>(`/cases/${caseId}/evidence/upload`, form)
      setNotice(r.status === 'failed' ? '已上传原件，但识别未完成：可在下方点击“重试”' : '材料已上传并触发入卷')
      setFile(null)
      setTitle('')
      const input = document.getElementById('evidence-file') as HTMLInputElement | null
      if (input) input.value = ''
      await loadEvidence(caseId, true)
    } catch (e: any) {
      setErr(e.message || '上传失败')
    } finally {
      setBusy(false)
    }
  }

  const retry = async (id: string) => {
    setErr('')
    try {
      await api.post(`/evidence/${id}/retry`)
      await loadEvidence(caseId, true)
    } catch (e: any) {
      setErr(e.message || '重试失败')
    }
  }

  return (
    <div>
      <Header />
      <div className="page">
        <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <div>
            <h1>案件材料上传入卷</h1>
            <p className="muted">支持 PDF / 图片 → 加密存 MinIO → OCR → 结构化 → 关联证据清单</p>
          </div>
          {caseId && <Link className="button-link" to={`/cases/${caseId}`}>返回案件详情</Link>}
        </div>

        {!params.caseId && (
          <div className="card">
            <label htmlFor="evidence-case-select">选择案件</label>
            <select id="evidence-case-select" value={caseId} onChange={e => e.target.value && nav(`/cases/${e.target.value}/evidence`)}>
              <option value="">— 请选择案件 —</option>
              {cases.map((c: any) => (
                <option key={c.case_id || c.id} value={c.case_id || c.id}>
                  {c.case_no} · {c.title}
                </option>
              ))}
            </select>
            {cases.length === 0 && <p className="hint">暂无可选案件（或当前账号无案件列表权限）</p>}
          </div>
        )}

        {caseId && (
          <form className="card" onSubmit={submit} aria-label="上传证据材料表单">
            <h3>上传新材料</h3>
            <label htmlFor="evidence-file">材料文件（PDF / PNG / JPG / BMP，≤20MB）</label>
            <input
              id="evidence-file"
              type="file"
              accept=".pdf,.png,.jpg,.jpeg,.bmp"
              onChange={e => setFile(e.target.files?.[0] || null)}
            />
            <label htmlFor="evidence-title">证据名称（可选，默认同文件名）</label>
            <input id="evidence-title" value={title} onChange={e => setTitle(e.target.value)} placeholder="如：借条原件、银行转账回单" />
            <label htmlFor="evidence-type">证据类型（可选，默认自动分类）</label>
            <select id="evidence-type" value={evType} onChange={e => setEvType(e.target.value)}>
              <option value="">自动识别分类</option>
              {EVIDENCE_TYPES.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
            <button type="submit" disabled={busy}>{busy ? '上传识别中…' : '上传并入卷'}</button>
          </form>
        )}

        {err && <div className="error card" role="alert"><p className="error">{err}</p></div>}
        {notice && <p className="hint" role="status">{notice}</p>}

        {caseId && (
          <section aria-label="证据清单">
            <h2>证据清单（{items.length}）{loading && <span className="muted small"> 刷新中…</span>}</h2>
            {loading && items.length === 0 && <div className="card skeleton">正在加载证据清单…</div>}
            {!loading && items.length === 0 && !err && <p className="hint">暂无入卷材料</p>}
            {items.map(ev => (
              <div className="card" key={ev.id} data-testid="evidence-card">
                <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
                  <div>
                    <h3>{ev.title} <span className="muted small">（{ev.evidence_type}）</span></h3>
                    <p className="muted small">{ev.filename} · 第 {ev.attempts} 次尝试{ev.ocr_provider ? ` · 识别源 ${ev.ocr_provider}` : ''}</p>
                  </div>
                  <span className="badge" style={{ background: STATUS_COLOR[ev.status] || '#475569' }}>{ev.status_label}</span>
                </div>
                <div className="row" style={{ marginTop: 8 }}>
                  <progress value={ev.progress} max={100} aria-label={`入卷进度 ${ev.progress}%`} style={{ flex: 1 }} />
                  <span className="small">{ev.progress}%</span>
                </div>
                {ev.confidence !== null && (
                  <p className="small" style={{ marginTop: 6 }}>
                    OCR 置信度：<b>{(ev.confidence * 100).toFixed(1)}%</b>
                  </p>
                )}
                {ev.needs_review && (
                  <p role="status" style={{ background: '#fef3c7', color: '#92400e', padding: '8px 10px', borderRadius: 6, marginTop: 6 }}>
                    置信度低于阈值或部分页需复核，请对照原件人工核对文字后再引用。
                  </p>
                )}
                {ev.status === 'failed' && (
                  <div style={{ marginTop: 8 }}>
                    <p className="error" role="alert">失败原因：{ev.error_message || '识别失败'}</p>
                    <button className="button-inline" onClick={() => retry(ev.id)}>重试入卷</button>
                  </div>
                )}
                {ev.structured && (ev.structured.dates?.length || ev.structured.amounts?.length || ev.structured.case_numbers?.length) && (
                  <div className="small" style={{ marginTop: 8 }}>
                    {ev.structured.dates?.length ? <p>日期要素：{ev.structured.dates.join('、')}</p> : null}
                    {ev.structured.amounts?.length ? <p>金额要素：{ev.structured.amounts.join('、')}</p> : null}
                    {ev.structured.case_numbers?.length ? <p>案号要素：{ev.structured.case_numbers.join('、')}</p> : null}
                  </div>
                )}
                {ev.ocr_preview && (
                  <details style={{ marginTop: 8 }}>
                    <summary style={{ cursor: 'pointer' }}>OCR 文本预览（已脱敏）</summary>
                    <pre className="report small" style={{ marginTop: 6 }}>{ev.ocr_preview}</pre>
                  </details>
                )}
                <div style={{ marginTop: 8 }}>
                  <button className="button-inline secondary" onClick={() => downloadFile(`/cases/${ev.case_id}/documents/${ev.document_id}/download`, ev.filename).catch(e => setErr(e.message))}>
                    下载原件
                  </button>
                </div>
              </div>
            ))}
          </section>
        )}
      </div>
    </div>
  )
}

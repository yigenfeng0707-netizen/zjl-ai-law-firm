import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { Header } from './pages'

const ENTITIES = [
  { key: 'laws', label: '法规条文', type: 'law' },
  { key: 'precedents', label: '判例摘要', type: 'precedent' },
  { key: 'templates', label: '文书模板', type: 'template' },
  { key: 'rules', label: '风险规则', type: 'rule' },
] as const
type Entity = (typeof ENTITIES)[number]['key']

const STATUS_CN: Record<string, string> = {
  draft: '草稿', pending_review: '待复核', published: '已发布', deprecated: '已下线', all: '全部',
}
const STATUS_COLOR: Record<string, string> = {
  draft: '#ca8a04', pending_review: '#2563eb', published: '#16a34a', deprecated: '#6b7280',
}
const PAGE_SIZE = 20

const EDITOR_FIELDS: Record<Entity, string[]> = {
  laws: ['law_name', 'article_no', 'content', 'validity', 'version', 'source', 'source_url', 'effective_date'],
  precedents: ['case_no', 'title', 'court', 'summary', 'holding', 'validity', 'source_url', 'case_type'],
  templates: ['code', 'name', 'doc_type', 'body', 'required_fields', 'change_note'],
  rules: ['code', 'name', 'rule_type', 'pattern', 'severity', 'suggestion', 'law_ref', 'enabled'],
}

function defaultDraft(entity: Entity): Record<string, unknown> {
  if (entity === 'laws') return { law_name: '', article_no: '', content: '', validity: 'effective' }
  if (entity === 'precedents') return { case_no: '', title: '', court: '', summary: '', validity: 'effective' }
  if (entity === 'templates') return { code: '', name: '', doc_type: 'lawyer_letter', body: '', required_fields: [] }
  return { code: '', name: '', rule_type: 'contract', pattern: '', severity: 'medium', suggestion: '', enabled: true }
}

function pickDraft(entity: Entity, row: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const k of EDITOR_FIELDS[entity]) {
    let v = row[k]
    if (k === 'required_fields' && typeof v === 'string') {
      try { v = JSON.parse(v) } catch { /* 保留原字符串 */ }
    }
    out[k] = v ?? ''
  }
  return out
}

export function AdminKb() {
  const [roles, setRoles] = useState<string[] | null>(null)
  const [entity, setEntity] = useState<Entity>('laws')
  const [status, setStatus] = useState('all')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [items, setItems] = useState<Record<string, any>[]>([])
  const [total, setTotal] = useState(0)
  const [msg, setMsg] = useState('')
  const [changes, setChanges] = useState<Record<string, any>[]>([])
  const [pkStatus, setPkStatus] = useState<Record<string, any> | null>(null)
  const [pkText, setPkText] = useState('')
  const [pkQuery, setPkQuery] = useState('')
  const [versions, setVersions] = useState<Record<string, any>[]>([])
  const [lawVersions, setLawVersions] = useState<Record<string, any>[]>([])
  const [lawVersionId, setLawVersionId] = useState('')
  const [versionTarget, setVersionTarget] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [editorMode, setEditorMode] = useState<'create' | 'edit' | 'revise'>('create')
  const [draftJson, setDraftJson] = useState('')
  const [importJson, setImportJson] = useState('')
  const [busy, setBusy] = useState(false)

  const isKbRole = roles !== null && roles.some(r => ['admin', 'super_admin', 'managing_partner'].includes(r))
  const canWrite = (roles || []).some(r => ['admin', 'super_admin'].includes(r))
  const canReview = isKbRole

  useEffect(() => {
    api.get<{ roles?: string[] }>('/auth/me')
      .then(m => setRoles(m.roles || []))
      .catch(e => { setRoles([]); setMsg(e.message) })
  }, [])

  const load = useCallback(async () => {
    if (!isKbRole) return
    try {
      const r = await api.get<any>(`/admin/kb/${entity}?status=${status}&q=${encodeURIComponent(q)}&page=${page}&page_size=${PAGE_SIZE}`)
      setItems(r.items || [])
      setTotal(r.total || 0)
    } catch (e: any) { setMsg(e.message) }
  }, [entity, status, q, page, isKbRole])

  const loadMeta = useCallback(() => {
    api.get<any>('/admin/kb/changes?page=1&page_size=30').then(r => setChanges(r.items || [])).catch(() => {})
  }, [])

  useEffect(() => { load() }, [entity, status, page, isKbRole]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!isKbRole) return
    loadMeta()
    api.get<any>('/admin/kb/pkulaw/status').then(setPkStatus).catch(e => setPkStatus({ error: e.message }))
  }, [isKbRole, loadMeta])

  const run = async (fn: () => Promise<string | void>, okMsg: string): Promise<boolean> => {
    setMsg(''); setBusy(true)
    try {
      const customMsg = await fn()
      setMsg(customMsg || okMsg)
      await load()
      loadMeta()
      return true
    } catch (e: any) {
      setMsg(e.message || '操作失败')
      return false
    } finally {
      setBusy(false)
    }
  }

  const openCreate = () => {
    setSelectedId(''); setEditorMode('create')
    setDraftJson(JSON.stringify(defaultDraft(entity), null, 2))
  }

  const openDraft = (i: Record<string, any>, mode: 'edit' | 'revise') => {
    setSelectedId(i.id); setEditorMode(mode); setVersionTarget('')
    setDraftJson(JSON.stringify(pickDraft(entity, i), null, 2))
  }

  const saveDraft = async () => {
    let body: Record<string, any>
    try { body = JSON.parse(draftJson) } catch { setMsg('JSON 格式不正确'); return }
    for (const k of ['effective_date', 'publish_date', 'repeal_date']) {
      if (body[k] === '' || body[k] === undefined) body[k] = null
    }
    const ok = editorMode === 'edit'
      ? await run(() => api.put(`/admin/kb/${entity}/${selectedId}`, body), '草稿已保存')
      : editorMode === 'revise'
        ? window.confirm('保存后该条目将进入修订草稿并走双人复核，确认继续？') && await run(() => api.post(`/admin/kb/${entity}`, body), '修订草稿已生成')
        : await run(() => api.post(`/admin/kb/${entity}`, body), '新增草稿已创建')
    if (ok) { setSelectedId(''); setDraftJson('') }
  }

  const batchImport = (dryRun: boolean) => {
    try {
      const parsed = JSON.parse(importJson)
      const list = Array.isArray(parsed) ? parsed : parsed.items
      if (!Array.isArray(list) || !list.length) { setMsg('请提供非空 JSON 数组'); return }
      const type = ENTITIES.find(e => e.key === entity)!.type
      if (dryRun) {
        run(async () => {
          const r = await api.post('/admin/kb/import', { entity_type: type, items: list, dry_run: true })
          return `预检：共 ${r.total} 条，错误 ${(r.errors || []).length} 条${r.errors?.length ? '：' + JSON.stringify(r.errors[0]) : ''}`
        }, '预检完成')
      } else {
        if (!window.confirm(`确认将 ${list.length} 条数据导入为当前分类的草稿？`)) return
        run(async () => {
          const r = await api.post('/admin/kb/import', { entity_type: type, items: list, dry_run: false })
          return `导入完成：成功 ${r.imported} / ${r.total}，失败 ${(r.errors || []).length}`
        }, '导入完成')
      }
    } catch (e: any) { setMsg(e.message || 'JSON 格式错误') }
  }

  const loadVersions = async (id: string) => {
    setSelectedId(id); setVersionTarget(id); setLawVersions([]); setDraftJson('')
    try {
      const r = await api.get<any>(`/admin/kb/templates/${id}/versions`)
      setVersions(r.items || [])
    } catch (e: any) { setMsg(e.message) }
  }

  const loadLawVersions = async (id: string) => {
    setSelectedId(id); setLawVersionId(id); setVersionTarget(''); setVersions([]); setDraftJson('')
    try {
      const r = await api.get<any>(`/admin/kb/laws/${id}/versions`)
      setLawVersions(r.items || [])
    } catch (e: any) { setMsg(e.message) }
  }

  const searchPkulaw = async () => {
    if (!pkQuery.trim()) { setMsg('请输入条文关键词'); return }
    if (!window.confirm('检索预览将调用北大法宝接口并消耗积分（约 25 分/次），确认？')) return
    setMsg(''); setBusy(true)
    try {
      const r = await api.post('/admin/kb/pkulaw/search', { fulltext: pkQuery, page_size: 5 })
      setPkText(r.text)
      setPkStatus(await api.get('/admin/kb/pkulaw/status'))
    } catch (e: any) { setMsg(e.message) } finally { setBusy(false) }
  }

  if (roles === null) return <div><Header /><div className="page"><p className="muted">正在校验权限…</p></div></div>
  if (!isKbRole) {
    return <div><Header /><div className="page"><h1>知识运营后台</h1><p className="error">当前账号无知识运营访问权限（仅限管理员与管理合伙人）。</p></div></div>
  }

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  return (
    <div>
      <Header />
      <div className="page">
        <h1>知识运营后台（T-16 / SPEC KB-02）</h1>
        <p className="hint">状态机：草稿 → 提交复核 → 复核通过发布 → 下线/失效；编辑人与复核人不得为同一人（服务端强制拦截自审与自失效）。</p>

        <div className="card row" style={{ gap: 8, flexWrap: 'wrap' }}>
          {ENTITIES.map(e => (
            <button key={e.key} className={entity === e.key ? '' : 'link'} onClick={() => { setEntity(e.key); setStatus('all'); setQ(''); setPage(1); setDraftJson(''); setVersionTarget(''); setLawVersionId('') }}>
              {e.label}
            </button>
          ))}
          <select value={status} onChange={e => { setStatus(e.target.value); setPage(1) }}>
            {Object.entries(STATUS_CN).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <input placeholder="搜索标题/编号" value={q} onChange={e => setQ(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { setPage(1); load() } }} />
          <button onClick={() => { setPage(1); load() }}>筛选</button>
          {canWrite && <button onClick={openCreate}>+ 新增草稿</button>}
          <span className="muted">共 {total} 条</span>
        </div>

        {msg && <p className="error" role="status">{msg}</p>}

        <div className="card" style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', fontSize: 13 }}>
            <thead>
              <tr><th>标题 / 编号</th><th>状态</th><th>版本</th><th>时效</th><th>来源</th><th>操作</th></tr>
            </thead>
            <tbody>
              {items.map(i => (
                <tr key={i.id}>
                  <td>{i.title || i.name || i.law_name || i.case_no || i.code} <span className="muted">{i.article_no || i.code || ''}</span></td>
                  <td><span className="badge" style={{ background: STATUS_COLOR[i.status] || '#6b7280' }}>{STATUS_CN[i.status] || i.status}</span></td>
                  <td>{i.version || '-'}</td>
                  <td>{i.validity || '-'}</td>
                  <td className="muted">{(i.source || i.source_url || '').slice(0, 36) || '-'}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    {i.status === 'draft' && canWrite && <>
                      <button className="link" disabled={busy} onClick={() => window.confirm('确认提交复核？') && run(() => api.post(`/admin/kb/${entity}/${i.id}/submit`, {}), '已提交复核')}>提交</button>
                      <button className="link" onClick={() => openDraft(i, 'edit')}>编辑</button>
                    </>}
                    {i.status === 'pending_review' && <>
                      {canWrite && <button className="link" onClick={() => openDraft(i, 'edit')}>修订</button>}
                      {canReview && <>
                        <button className="link" disabled={busy} onClick={() => window.confirm('确认复核通过并发布？（自审将被服务端拒绝）') && run(() => api.post(`/admin/kb/${entity}/${i.id}/review`, { action: 'approve' }), '复核通过')}>通过</button>
                        <button className="link" disabled={busy} onClick={() => { const reason = window.prompt('驳回原因：', '需修订'); if (reason !== null) run(() => api.post(`/admin/kb/${entity}/${i.id}/review`, { action: 'reject', reason }), '已驳回为草稿') }}>驳回</button>
                      </>}
                    </>}
                    {i.status === 'published' && <>
                      {canWrite && <button className="link" onClick={() => openDraft(i, 'revise')}>发起修订</button>}
                      {canReview && <button className="link" disabled={busy} onClick={() => { const by = window.prompt(entity === 'laws' ? '请输入失效依据/替代法条（可留空）：' : '确认下线原因（可留空）：', ''); if (by !== null) run(() => api.post(`/admin/kb/${entity}/${i.id}/repeal${entity === 'laws' && by ? `?repealed_by=${encodeURIComponent(by)}` : ''}`, {}), '已下线/失效') }}>失效</button>}
                      {entity === 'laws' && <button className="link" onClick={() => loadLawVersions(i.id)}>版本链</button>}
                      {entity === 'templates' && <button className="link" onClick={() => loadVersions(i.id)}>版本/回滚</button>}
                    </>}
                  </td>
                </tr>
              ))}
              {!items.length && <tr><td colSpan={6} className="muted">暂无数据</td></tr>}
            </tbody>
          </table>
          <div className="row" style={{ marginTop: 10, gap: 10 }}>
            <button className="link" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>上一页</button>
            <span className="muted">第 {page} / {totalPages} 页</span>
            <button className="link" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)}>下一页</button>
          </div>
        </div>

        {draftJson && (
          <div className="card">
            <h3>{editorMode === 'edit' ? `编辑草稿（${selectedId}）` : editorMode === 'revise' ? `发起修订（${selectedId}）` : '新增知识草稿'}</h3>
            <p className="muted">编辑实体字段 JSON；保存后需提交复核，由另一名账号复核发布。</p>
            <textarea rows={12} style={{ width: '100%' }} value={draftJson} onChange={e => setDraftJson(e.target.value)} />
            <div className="row" style={{ gap: 8, marginTop: 8 }}>
              <button disabled={busy} onClick={saveDraft}>保存</button>
              <button className="link" onClick={() => { setSelectedId(''); setDraftJson('') }}>取消</button>
            </div>
          </div>
        )}

        {versionTarget && (versions.length > 0 || selectedId) && entity === 'templates' && (
          <div className="card">
            <h3>模板版本历史（{selectedId}）</h3>
            {!versions.length && <p className="muted">暂无已发布历史版本</p>}
            {versions.map(v => (
              <div key={v.log_id} className="row" style={{ gap: 8, marginBottom: 6 }}>
                <span className="badge">{v.version}</span>
                <span className="muted">{v.action} · {v.created_at?.slice(0, 19).replace('T', ' ')}</span>
                <button className="link" onClick={() => window.confirm(`回滚到 ${v.version} 将生成新版本并需双人复核约束，确认？`) && run(() => api.post(`/admin/kb/templates/${selectedId}/rollback`, { target_version: v.version }), '回滚成功')}>回滚到此版</button>
              </div>
            ))}
          </div>
        )}

        {entity === 'laws' && lawVersionId && (
          <div className="card">
            <h3>法规版本链（{lawVersionId}）</h3>
            {!lawVersions.length && <p className="muted">暂无版本链记录</p>}
            {lawVersions.map(v => (
              <div key={v.id} className="row" style={{ gap: 8, marginBottom: 4 }}>
                <span className="badge">{v.version_label}</span>
                <span className="muted">{v.validity} · {v.is_current ? '当前版本' : '历史版本'} · {v.effective_date?.slice(0, 10) || '-'}</span>
                {v.source_url && <a href={v.source_url} target="_blank" rel="noreferrer" className="link">来源</a>}
              </div>
            ))}
          </div>
        )}

        {canWrite && (
          <div className="card">
            <h3>批量导入草稿（当前分类：{ENTITIES.find(e => e.key === entity)?.label}）</h3>
            <textarea rows={4} style={{ width: '100%' }} placeholder='[{"law_name":"...","article_no":"第一条","content":"..."}]'
              value={importJson} onChange={e => setImportJson(e.target.value)} />
            <div className="row" style={{ gap: 8, marginTop: 8 }}>
              <button className="link" onClick={() => batchImport(true)}>dry-run 预检</button>
              <button disabled={busy} onClick={() => batchImport(false)}>导入为草稿</button>
            </div>
          </div>
        )}

        <div className="card">
          <h3>北大法宝状态与检索预览</h3>
          {pkStatus?.error ? <p className="error">法宝状态查询失败：{pkStatus.error}</p> : (
            <p className="muted">
              已启用：{String(pkStatus?.enabled ?? '-')} · 积分余额：{pkStatus?.balance ?? '-'} · 工具数：{pkStatus?.tools ?? '-'} · 今日预算内调用受网关护栏限制
            </p>
          )}
          <div className="row" style={{ gap: 8 }}>
            <input placeholder="条文关键词" value={pkQuery} onChange={e => setPkQuery(e.target.value)} />
            <button disabled={busy} onClick={searchPkulaw}>检索预览（消耗积分，不自动入库）</button>
          </div>
          {pkText && <pre style={{ whiteSpace: 'pre-wrap', maxHeight: 260, overflow: 'auto' }}>{pkText.slice(0, 3000)}</pre>}
        </div>

        <div className="card">
          <h3>最近知识变更日志</h3>
          {changes.map(c => (
            <div key={c.id} className="row" style={{ gap: 8, fontSize: 13, marginBottom: 4 }}>
              <span className="badge">{c.action}</span>
              <span className="muted">{c.entity_type} / {c.entity_id.slice(0, 12)}</span>
              <span className="muted">{c.created_at?.slice(0, 19).replace('T', ' ')}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

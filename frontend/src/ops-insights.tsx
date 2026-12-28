import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { Header } from './pages'

interface CostSummary { days: number; group_by: string; totals: { calls: number; total_tokens: number; cost_cny: number }; items: { key: string; calls: number; total_tokens: number; cost_cny: number }[] }
interface BudgetCheck { daily_cost_cny: number; monthly_cost_cny: number; budgets_cny: { daily: number; monthly: number; per_case: number }; breaches: any[] }
interface DriftReport { metrics: Record<string, number | null>; samples: Record<string, number>; breaches: { metric: string; value: number; threshold: number; message: string }[]; alerts_created?: number }

export function OpsInsights() {
  const [groupBy, setGroupBy] = useState('model')
  const [days, setDays] = useState(7)
  const [cost, setCost] = useState<CostSummary | null>(null)
  const [budget, setBudget] = useState<BudgetCheck | null>(null)
  const [drift, setDrift] = useState<DriftReport | null>(null)
  const [alerts, setAlerts] = useState<any[]>([])
  const [traceId, setTraceId] = useState('')
  const [traceData, setTraceData] = useState<any>(null)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  const loadAll = useCallback(() => {
    Promise.all([
      api.get<CostSummary>(`/observability/cost/summary?days=${days}&group_by=${groupBy}`),
      api.get<BudgetCheck>('/observability/cost/budgets'),
      api.get<DriftReport>('/observability/drift/report?days=1'),
      api.get<{ items: any[] }>('/observability/alerts?limit=30'),
    ]).then(([c, b, d, a]) => {
      setCost(c); setBudget(b); setDrift(d); setAlerts(a.items); setErr('')
    }).catch(e => setErr(`加载失败（需 audit:read 权限，如管理员/财务/合伙人/QA）：${e.message}`))
  }, [days, groupBy])

  useEffect(() => { loadAll() }, [loadAll])

  const runDriftCheck = async (archive: boolean) => {
    try {
      const r = await api.post<DriftReport & { archived_files: string[] }>(`/observability/drift/check?days=1&archive=${archive}`, {})
      setDrift(r); setMsg(archive ? `漂移报告已归档：${r.archived_files.join('、')}` : `检查完成，新建告警 ${r.alerts_created} 条`)
      loadAll()
    } catch (e: any) { setErr(e.message) }
  }

  const queryTrace = async () => {
    if (!traceId.trim()) return
    try { setTraceData(await api.get(`/observability/trace/${traceId.trim()}`)); setErr('') } catch (e: any) { setErr(e.message) }
  }

  const fmtPct = (v: number | null | undefined) => v === null || v === undefined ? '—（样本不足）' : `${(v * 100).toFixed(1)}%`

  return (
    <div>
      <Header />
      <div className="page" style={{ maxWidth: 1180 }}>
        <h1>质量漂移、成本与链路看板</h1>
        <p className="hint">数据源：LLM 调用明细用量表、Agent 运行记录与审计链；敏感字段已脱敏。</p>
        {err && <p className="error">{err}</p>}
        {msg && <p className="hint" style={{ color: '#166534' }}>{msg}</p>}

        <div className="card">
          <h3>成本看板（按模型 / 案件 / 租户 / 档位）</h3>
          <div className="row" style={{ marginBottom: 10 }}>
            <select value={groupBy} onChange={e => setGroupBy(e.target.value)}>
              <option value="model">按模型</option><option value="case">按案件</option><option value="tenant">按租户</option><option value="tier">按档位</option>
            </select>
            <select value={days} onChange={e => setDays(Number(e.target.value))}>
              <option value={1}>近 1 天</option><option value={7}>近 7 天</option><option value={30}>近 30 天</option>
            </select>
            <button onClick={loadAll}>刷新</button>
          </div>
          {cost && (
            <>
              <p className="muted">合计：调用 {cost.totals.calls} 次 · Token {cost.totals.total_tokens.toLocaleString()} · 估算成本 <b>{cost.totals.cost_cny.toFixed(4)} 元</b></p>
              <table className="table" style={{ marginTop: 8 }}>
                <thead><tr><th>维度</th><th>调用次数</th><th>Token 数</th><th>费用（元）</th></tr></thead>
                <tbody>{cost.items.map(it => <tr key={it.key}><td>{it.key}</td><td>{it.calls}</td><td>{it.total_tokens.toLocaleString()}</td><td>{it.cost_cny.toFixed(4)}</td></tr>)}</tbody>
              </table>
            </>
          )}
        </div>

        {budget && (
          <div className="card">
            <h3>预算与单案成本护栏</h3>
            <p>今日已发生 <b>{budget.daily_cost_cny.toFixed(4)}</b> / 日预算 {budget.budgets_cny.daily} 元；本月 <b>{budget.monthly_cost_cny.toFixed(4)}</b> / 月预算 {budget.budgets_cny.monthly} 元；单案告警阈值 {budget.budgets_cny.per_case} 元。</p>
            {budget.breaches.length > 0 && <p className="error">当前有 {budget.breaches.length} 项超阈，已落告警并推送通知。</p>}
          </div>
        )}

        {drift && (
          <div className="card">
            <h3>线上质量漂移（近 1 天滚动窗口）</h3>
            <table className="table">
              <thead><tr><th>指标</th><th>当前值</th></tr></thead>
              <tbody>
                <tr><td>门禁失败率</td><td>{fmtPct(drift.metrics.gate_fail_rate)}</td></tr>
                <tr><td>Agent 降级/失败率</td><td>{fmtPct(drift.metrics.degraded_rate)}</td></tr>
                <tr><td>模型兜底触发率</td><td>{fmtPct(drift.metrics.fallback_rate)}</td></tr>
                <tr><td>LLM JSON 解析失败率</td><td>{fmtPct(drift.metrics.llm_parse_error_rate)}</td></tr>
                <tr><td>人工终审驳回率</td><td>{fmtPct(drift.metrics.human_reject_rate)}</td></tr>
                <tr><td>平均单案 LLM 成本</td><td>{drift.metrics.avg_case_cost_cny !== null ? `${drift.metrics.avg_case_cost_cny} 元` : '—'}</td></tr>
              </tbody>
            </table>
            <p className="muted small">样本量：{JSON.stringify(drift.samples)}</p>
            <div className="row">
              <button onClick={() => runDriftCheck(false)}>执行漂移检查（写告警）</button>
              <button onClick={() => runDriftCheck(true)} style={{ background: '#15803d' }}>检查并归档报告</button>
            </div>
          </div>
        )}

        <div className="card">
          <h3>链路追踪与日志检索（按 trace_id）</h3>
          <div className="row">
            <input placeholder="输入业务 trace_id（trc_...，见响应头 X-Trace-Id）" value={traceId} onChange={e => setTraceId(e.target.value)} />
            <button onClick={queryTrace}>检索</button>
          </div>
          {traceData && (
            <div style={{ marginTop: 10 }}>
              <p className="muted">匹配 span {traceData.span_count} 条 · 日志 {traceData.logs.length} 条</p>
              {traceData.spans.map((s: any) => (
                <div key={s.span_id} className="row small" style={{ padding: '4px 0', borderBottom: '1px solid #f3f4f6' }}>
                  <span className="badge" style={{ background: s.status === 'ERROR' ? '#dc2626' : '#2563eb' }}>{s.status}</span>
                  <b>{s.name}</b><span className="muted">{s.duration_ms} ms</span><span className="muted">父 {s.parent_span_id?.slice(0, 8) || '—'}</span>
                </div>
              ))}
              {traceData.logs.length > 0 && <pre className="report" style={{ marginTop: 8 }}>{traceData.logs.map((l: any) => JSON.stringify(l)).join('\n')}</pre>}
            </div>
          )}
        </div>

        <div className="card">
          <h3>最近告警事件</h3>
          {alerts.length === 0 && <p className="hint">暂无告警</p>}
          {alerts.map(a => <div key={a.id} className="row" style={{ padding: '6px 0', borderBottom: '1px solid #f3f4f6' }}><span className="badge" style={{ background: '#ea580c' }}>{a.kind}</span><span>{a.message}</span><span className="muted small">{(a.created_at || '').slice(0, 16).replace('T', ' ')}</span></div>)}
        </div>
      </div>
    </div>
  )
}

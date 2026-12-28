// API 客户端：JWT 自动携带 + 统一错误处理
const BASE = '/api/v1'

let accessToken = localStorage.getItem('access_token') || ''
let csrfToken = localStorage.getItem('csrf_token') || ''

export function setAuth(access: string, refresh: string, csrf: string) {
  accessToken = access
  csrfToken = csrf
  localStorage.setItem('access_token', access)
  localStorage.setItem('refresh_token', refresh)
  localStorage.setItem('csrf_token', csrf)
}

export function clearAuth() {
  accessToken = ''
  csrfToken = ''
  localStorage.clear()
}

export function isLoggedIn(): boolean {
  return !!accessToken
}

export class ApiError extends Error {
  status: number
  code?: string
  constructor(status: number, message: string, code?: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

// access token 过期时的单飞 refresh：并发 401 只发一次 /auth/refresh
let refreshPromise: Promise<boolean> | null = null

async function tryRefresh(): Promise<boolean> {
  const refresh = localStorage.getItem('refresh_token')
  if (!refresh) return false
  try {
    const resp = await fetch(BASE + '/auth/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: refresh }),
    })
    if (!resp.ok) return false
    const b = await resp.json()
    setAuth(b.access_token, b.refresh_token, b.csrf_token)
    return true
  } catch {
    return false
  }
}

async function req<T = any>(method: string, path: string, data?: any, isRetry = false): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`
  if (method !== 'GET') headers['X-Request-Nonce'] = crypto.randomUUID()
  if (method !== 'GET' && csrfToken) headers['X-CSRF-Token'] = csrfToken

  const resp = await fetch(BASE + path, {
    method,
    headers,
    body: data ? JSON.stringify(data) : undefined,
  })
  if (resp.status === 401 && !isRetry && path !== '/auth/login') {
    // 尝试用 refresh token 续期后重试一次；失败才清登录态
    refreshPromise = refreshPromise || tryRefresh().finally(() => { refreshPromise = null })
    if (await refreshPromise) return req<T>(method, path, data, true)
  }
  const body = await resp.json().catch(() => ({}))
  if (!resp.ok) {
    if (resp.status === 401) clearAuth()
    throw new ApiError(resp.status, body.detail?.message || body.message || body.detail || '请求失败', body.detail?.code || body.code)
  }
  return body as T
}

export const api = {
  get: <T = any>(path: string) => req<T>('GET', path),
  post: <T = any>(path: string, data?: any) => req<T>('POST', path, data),
  put: <T = any>(path: string, data?: any) => req<T>('PUT', path, data),
}

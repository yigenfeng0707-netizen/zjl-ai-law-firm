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

async function req<T = any>(method: string, path: string, data?: any): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`
  if (data) headers['X-Request-Nonce'] = crypto.randomUUID()
  if (data && csrfToken) headers['X-CSRF-Token'] = csrfToken

  const resp = await fetch(BASE + path, {
    method,
    headers,
    body: data ? JSON.stringify(data) : undefined,
  })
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
}

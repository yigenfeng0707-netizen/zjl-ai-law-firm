// API 客户端：httpOnly Cookie 会话 + CSRF 双提交 + 统一错误处理
// 令牌不再写入 localStorage，浏览器 JS 无法读取 access/refresh token。
const BASE = '/api/v1'

function readCookie(name: string): string {
  const m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'))
  return m ? decodeURIComponent(m[1]) : ''
}

let csrfToken = readCookie('zjl_csrf')
let authenticated = !!csrfToken

export function setAuth(_access?: string, _refresh?: string, csrf?: string) {
  if (csrf) {
    csrfToken = csrf
    document.cookie = `zjl_csrf=${encodeURIComponent(csrf)}; Path=/; SameSite=Lax`
  }
  authenticated = true
}

export function clearAuth() {
  csrfToken = ''
  authenticated = false
  document.cookie = 'zjl_csrf=; Max-Age=0; Path=/'
}

export function isLoggedIn(): boolean {
  return authenticated || !!readCookie('zjl_csrf')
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
  if (!isLoggedIn()) return false
  try {
    const resp = await fetch(BASE + '/auth/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({}),
    })
    if (!resp.ok) return false
    const b = await resp.json()
    setAuth(undefined, undefined, b.csrf_token)
    return true
  } catch {
    return false
  }
}

async function req<T = any>(method: string, path: string, data?: any, isRetry = false, netAttempt = 0): Promise<T> {
  if (!csrfToken) csrfToken = readCookie('zjl_csrf')
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (method !== 'GET') headers['X-Request-Nonce'] = crypto.randomUUID()
  if (method !== 'GET' && csrfToken) headers['X-CSRF-Token'] = csrfToken

  let resp: Response
  try {
    resp = await fetch(BASE + path, {
      method,
      headers,
      credentials: 'include',
      body: data !== undefined ? JSON.stringify(data) : undefined,
    })
  } catch {
    // 弱网抖动：仅对幂等 GET 自动重试（最多 2 次，指数退避），写请求绝不盲目重发
    if (method === 'GET' && netAttempt < 2) {
      await new Promise(r => setTimeout(r, 400 * (netAttempt + 1)))
      return req<T>(method, path, data, isRetry, netAttempt + 1)
    }
    throw new ApiError(0, '网络连接异常，请检查网络后点击重试', 'NETWORK_ERROR')
  }
  if (method === 'GET' && [502, 503, 504].includes(resp.status) && netAttempt < 2) {
    await new Promise(r => setTimeout(r, 400 * (netAttempt + 1)))
    return req<T>(method, path, data, isRetry, netAttempt + 1)
  }
  const skipRefresh = path.startsWith('/auth/login') || path.startsWith('/auth/register') || path === '/auth/refresh'
  if (resp.status === 401 && !isRetry && !skipRefresh) {
    // 尝试用 httpOnly refresh cookie 续期后重试一次；失败才清登录态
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

export async function uploadFile<T = any>(path: string, form: FormData): Promise<T> {
  if (!csrfToken) csrfToken = readCookie('zjl_csrf')
  const headers: Record<string, string> = { 'X-Request-Nonce': crypto.randomUUID() }
  if (csrfToken) headers['X-CSRF-Token'] = csrfToken
  const resp = await fetch(BASE + path, { method: 'POST', headers, credentials: 'include', body: form })
  const body = await resp.json().catch(() => ({}))
  if (!resp.ok) {
    throw new ApiError(resp.status, body.detail?.message || body.message || body.detail || '上传失败', body.detail?.code || body.code)
  }
  return body as T
}

export const api = {
  get: <T = any>(path: string) => req<T>('GET', path),
  post: <T = any>(path: string, data?: any) => req<T>('POST', path, data),
  put: <T = any>(path: string, data?: any) => req<T>('PUT', path, data),
}

// 从 Content-Disposition 解析文件名（兼容大小写、引号与普通 filename= 形式）
export function filenameFromContentDisposition(cd: string, fallbackName = 'export.txt'): string {
  const star = cd.match(/filename\*\s*=\s*utf-8''([^;]+)/i)
  if (star) {
    try {
      const decoded = decodeURIComponent(star[1].trim().replace(/^"|"$/g, ''))
      if (decoded) return decoded
    } catch {
      // 编码非法时继续尝试普通 filename= 或 fallbackName
    }
  }
  const plain = cd.match(/filename\s*=\s*"([^"]+)"/i) || cd.match(/filename\s*=\s*([^;]+)/i)
  const value = plain?.[1]?.trim()
  return value || fallbackName
}

// 带 Cookie 鉴权的文件下载（导出终审文书等）
export async function downloadFile(path: string, fallbackName = 'export.txt'): Promise<void> {
  const resp = await fetch(BASE + path, { method: 'GET', credentials: 'include' })
  if (!resp.ok) {
    const b = await resp.json().catch(() => ({} as any))
    const detail = (b as any)?.detail
    const msg =
      (b as any)?.message ||
      detail?.message ||
      (typeof detail === 'string' ? detail : '') ||
      '下载失败'
    throw new ApiError(resp.status, msg, detail?.code || (b as any)?.code)
  }
  const blob = await resp.blob()
  const filename = filenameFromContentDisposition(resp.headers.get('Content-Disposition') || '', fallbackName)
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.rel = 'noopener'
  a.style.display = 'none'
  document.body.appendChild(a)
  try {
    a.click()
  } finally {
    a.remove()
    // 必须延迟回收 blob URL：同步 revoke 会让浏览器尚未开始下载就丢失数据源，导致偶发不触发 download 事件
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }
}

import { Component, type ErrorInfo, type ReactNode } from 'react'

interface Props { children: ReactNode }
interface State { error: Error | null }

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('ui_error_boundary', error.message, info.componentStack)
  }

  render() {
    if (this.state.error) {
      return (
        <main className="center" role="alert" aria-live="assertive">
          <div className="card login" style={{ width: 460 }}>
            <h2>页面出现异常</h2>
            <p className="muted">系统已拦截本次渲染错误，您的数据不会因页面崩溃而丢失。</p>
            <p className="small muted" style={{ wordBreak: 'break-all' }}>{this.state.error.message}</p>
            <div className="row">
              <button type="button" onClick={() => window.location.reload()}>重新加载页面</button>
              <button type="button" onClick={() => { window.location.href = '/cases' }}>返回工作台首页</button>
            </div>
          </div>
        </main>
      )
    }
    return this.props.children
  }
}

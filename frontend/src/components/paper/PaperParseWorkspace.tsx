'use client'

/**
 * 试卷解析双通道切换容器（D4 外部 AI 解析 + D5 系统内解析）。
 *
 * 切换仅改变当前展示通道与 URL ?mode= 参数：
 * 绝不自动把已上传材料、提示词或任务数据转发到另一通道或任何外部服务。
 */

import { useEffect, useState, type ReactNode } from 'react'

export type PaperParseMode = 'external' | 'inapp'

export interface PaperParseWorkspaceProps {
  externalPanel: ReactNode
  inAppPanel: ReactNode
  initialMode?: PaperParseMode
}

export function PaperParseWorkspace({
  externalPanel,
  inAppPanel,
  initialMode = 'external',
}: PaperParseWorkspaceProps) {
  const [mode, setMode] = useState<PaperParseMode>(initialMode)

  useEffect(() => {
    if (typeof window === 'undefined') return
    const sp = new URLSearchParams(window.location.search)
    const raw = (sp.get('mode') || '').toLowerCase()
    if (raw === 'inapp') setMode('inapp')
    else if (raw === 'external') setMode('external')
    const onSwitch = (ev: Event) => {
      const detail = (ev as CustomEvent<string>).detail
      if (detail === 'inapp' || detail === 'external') {
        switchMode(detail)
      }
    }
    window.addEventListener('paper-parse:switch-mode', onSwitch)
    return () => window.removeEventListener('paper-parse:switch-mode', onSwitch)
  }, [])

  function switchMode(next: PaperParseMode) {
    setMode(next)
    if (typeof window !== 'undefined') {
      const url = new URL(window.location.href)
      url.searchParams.set('mode', next)
      window.history.replaceState(null, '', url.toString())
    }
  }

  return (
    <div className="space-y-4" data-testid="paper-parse-workspace">
      <div
        className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-white p-2"
        role="tablist"
        aria-label="试卷解析通道切换"
      >
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'external'}
            data-testid="tab-mode-external"
            onClick={() => switchMode('external')}
            className={`rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
              mode === 'external'
                ? 'bg-sky-600 text-white shadow-sm'
                : 'text-slate-600 hover:bg-slate-100'
            }`}
          >
            外部 AI 解析（免密钥）
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'inapp'}
            data-testid="tab-mode-inapp"
            onClick={() => switchMode('inapp')}
            className={`rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
              mode === 'inapp'
                ? 'bg-sky-600 text-white shadow-sm'
                : 'text-slate-600 hover:bg-slate-100'
            }`}
          >
            系统内解析（应用内读图模型）
          </button>
        </div>
        <p className="px-2 text-xs text-slate-500">
          双通道相互独立：切换时不会自动转发任何材料或调用模型
        </p>
      </div>

      <div
        role="tabpanel"
        data-testid="panel-slot-external"
        hidden={mode !== 'external'}
        aria-hidden={mode !== 'external'}
        className={mode === 'external' ? '' : 'hidden'}
      >
        {externalPanel}
      </div>
      <div
        role="tabpanel"
        data-testid="panel-slot-inapp"
        hidden={mode !== 'inapp'}
        aria-hidden={mode !== 'inapp'}
        className={mode === 'inapp' ? '' : 'hidden'}
      >
        {inAppPanel}
      </div>
    </div>
  )
}

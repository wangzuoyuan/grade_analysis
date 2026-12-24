'use client'

// C3 / Issue #16：AI 模型连接管理与按用途分配设置卡。
// - 多连接：新增 / 编辑 / 能力实测（文字·图像·结构化）/ 停用恢复 / 删除检查；
// - 密钥仅后端保存：列表只显示掩码，编辑留空 = 保持不变；
// - 用途分配：对话助手 / 试卷解析 / 作业关联 / 学情报告；作业关联默认关闭；
// - 未导入环境配置时对话助手回落 backend/.env（旧配置原样可用），可一键导入。

import {useCallback, useEffect, useState} from 'react'
import {AlertCircle, Bot, Pencil, Plus, RefreshCw} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {Button} from '@/components/ui/button'
import {Card, CardContent, CardDescription, CardHeader, CardTitle} from '@/components/ui/card'
import {Input} from '@/components/ui/input'
import {Skeleton} from '@/components/ui/skeleton'

const ENDPOINT = '/api/v1/ai-models'

type Ability = {status: 'untested' | 'ok' | 'failed'; tested_at: string; detail: string}
type Connection = {
  id: number
  name: string
  provider: 'anthropic' | 'openai'
  base_url: string
  api_key_set: boolean
  api_key_masked: string
  model: string
  max_tokens: number | null
  enabled: boolean
  remark: string
  abilities: Record<'text' | 'image' | 'structured', Ability>
  bound_purposes: string[]
  created_at: string
  updated_at: string
}
type Purpose = {
  purpose: 'chat' | 'paper_parse' | 'homework_link' | 'report'
  label: string
  connection_id: number | null
  connection_name: string | null
  connection_enabled: boolean
  provider: string | null
  model: string | null
  source: 'db' | 'env' | 'none'
  resolvable: boolean
  image_verified: boolean
  abilities: Record<string, Ability>
}
type EnvFallback = {
  available: boolean
  provider: string | null
  base_url: string
  model: string | null
  api_key_set: boolean
  api_key_masked: string
}
type Overview = {connections: Connection[]; purposes: Purpose[]; env_fallback: EnvFallback}

const PURPOSE_LABEL: Record<Purpose['purpose'], string> = {
  chat: '对话助手',
  paper_parse: '试卷解析',
  homework_link: '作业关联',
  report: '学情报告',
}
const PURPOSE_HINT: Record<Purpose['purpose'], string> = {
  chat: '工作台 AI 助手（多轮对话与查数工具）',
  paper_parse: '试卷逐卷解析（后续版本接入；需要图像能力）',
  homework_link: '作业与知识点关联推荐（默认关闭，开启须绑定连接）',
  report: '学情报告生成（后续版本接入）',
}
const PROVIDER_LABEL: Record<Connection['provider'], string> = {
  anthropic: 'Anthropic 兼容',
  openai: 'OpenAI 兼容',
}
const ABILITY_LABEL: Record<string, string> = {text: '文字', image: '图像', structured: '结构化'}
const CAPABILITY_OPTIONS: {value: keyof Connection['abilities']; label: string}[] = [
  {value: 'text', label: '文字'},
  {value: 'image', label: '图像'},
  {value: 'structured', label: '结构化'},
]

type FormState = {
  name: string
  provider: Connection['provider']
  base_url: string
  api_key: string
  model: string
  max_tokens: string
  remark: string
}
const EMPTY_FORM: FormState = {name: '', provider: 'anthropic', base_url: '', api_key: '', model: '', max_tokens: '', remark: ''}

async function errorText(res: Response): Promise<string> {
  const body = await res.json().catch(() => null) as {detail?: string} | null
  return body?.detail || `请求失败（HTTP ${res.status}）`
}

function AbilityBadges({abilities}: {abilities: Record<string, Ability>}) {
  return (
    <span className="flex flex-wrap items-center gap-1">
      {(['text', 'image', 'structured'] as const).map(key => {
        const a = abilities[key]
        const status = a?.status ?? 'untested'
        const mark = status === 'ok' ? '✓' : status === 'failed' ? '✗' : '—'
        const tone = status === 'ok'
          ? 'border-success-300 bg-success-50 text-success-700'
          : status === 'failed'
            ? 'border-rose-300 bg-rose-50 text-rose-700'
            : 'border-slate-200 bg-white text-slate-400'
        return (
          <Badge key={key} variant="outline" className={`text-[10px] ${tone}`} title={a?.detail || '未实测'}>
            {ABILITY_LABEL[key]} {mark}
          </Badge>
        )
      })}
    </span>
  )
}

export function AiModelSettingsCard() {
  const [overview, setOverview] = useState<Overview | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState<null | {mode: 'create'} | {mode: 'edit'; id: number}>(null)
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [testChoice, setTestChoice] = useState<Record<number, 'text' | 'image' | 'structured'>>({})
  const [nonce, setNonce] = useState(0)
  const reload = useCallback(() => setNonce(n => n + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    fetch(ENDPOINT, {signal: controller.signal, headers: {Accept: 'application/json'}})
      .then(async res => {
        if (!res.ok) throw new Error(await errorText(res))
        return res.json() as Promise<Overview>
      })
      .then(value => {if (!controller.signal.aborted) setOverview(value)})
      .catch(reason => {if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '读取 AI 模型连接失败')})
      .finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [nonce])

  function startCreate() {
    setForm(EMPTY_FORM)
    setError(null); setNotice(null)
    setEditing({mode: 'create'})
  }

  function startEdit(row: Connection) {
    setForm({
      name: row.name,
      provider: row.provider,
      base_url: row.base_url,
      api_key: '', // 留空 = 保持不变（后端不回显密钥）
      model: row.model,
      max_tokens: row.max_tokens ? String(row.max_tokens) : '',
      remark: row.remark,
    })
    setError(null); setNotice(null)
    setEditing({mode: 'edit', id: row.id})
  }

  async function save() {
    if (!form.name.trim() || !form.model.trim()) {
      setError('连接名称与模型名不能为空')
      return
    }
    const maxTokens = form.max_tokens.trim() === '' ? null : Number(form.max_tokens)
    if (maxTokens !== null && (!Number.isInteger(maxTokens) || maxTokens <= 0)) {
      setError('回答长度上限须为正整数或留空')
      return
    }
    setBusy(true); setError(null)
    try {
      const isCreate = editing?.mode === 'create'
      const body: Record<string, unknown> = {
        name: form.name.trim(),
        provider: form.provider,
        base_url: form.base_url.trim(),
        model: form.model.trim(),
        max_tokens: maxTokens,
        remark: form.remark.trim(),
      }
      if (form.api_key.trim() !== '' || isCreate) body.api_key = form.api_key.trim()
      const res = await fetch(isCreate ? ENDPOINT : `${ENDPOINT}/${editing!.id}`, {
        method: isCreate ? 'POST' : 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await errorText(res))
      setEditing(null)
      setNotice(isCreate ? '连接已新增，可执行能力实测并分配用途' : '连接已保存（密钥留空即保持不变）')
      reload()
    } catch (reason) {setError(reason instanceof Error ? reason.message : '保存失败')}
    finally {setBusy(false)}
  }

  async function toggleEnabled(row: Connection) {
    setBusy(true); setError(null)
    try {
      const res = await fetch(`${ENDPOINT}/${row.id}/enabled`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({enabled: !row.enabled}),
      })
      if (!res.ok) throw new Error(await errorText(res))
      setNotice(row.enabled ? `连接「${row.name}」已停用，其绑定用途按回退规则解析` : `连接「${row.name}」已恢复`)
      reload()
    } catch (reason) {setError(reason instanceof Error ? reason.message : '操作失败')}
    finally {setBusy(false)}
  }

  async function remove(row: Connection) {
    if (!window.confirm(`删除连接「${row.name}」？删除后不可恢复；仍被用途绑定时须先解绑。`)) return
    setBusy(true); setError(null)
    try {
      const res = await fetch(`${ENDPOINT}/${row.id}`, {method: 'DELETE'})
      if (!res.ok) throw new Error(await errorText(res))
      setNotice(`连接「${row.name}」已删除`)
      reload()
    } catch (reason) {setError(reason instanceof Error ? reason.message : '删除失败')}
    finally {setBusy(false)}
  }

  async function testAbility(row: Connection, capability: 'text' | 'image' | 'structured') {
    const key = `${row.id}:${capability}`
    setBusy(true); setError(null); setNotice(null)
    try {
      const res = await fetch(`${ENDPOINT}/${row.id}/test`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({capability}),
      })
      const body = await res.json().catch(() => null) as {detail?: string} | null
      if (!res.ok) throw new Error(body?.detail || `请求失败（HTTP ${res.status}）`)
      setNotice(`「${row.name}」${ABILITY_LABEL[capability]}能力实测结果：${body?.detail || ''}`)
      reload()
    } catch (reason) {setError(reason instanceof Error ? reason.message : '测试失败')}
    finally {setBusy(false)}
  }

  async function bindPurpose(purpose: Purpose['purpose'], connectionId: number | null) {
    setBusy(true); setError(null)
    try {
      const res = await fetch(`${ENDPOINT}/purposes/${purpose}`, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({connection_id: connectionId}),
      })
      if (!res.ok) throw new Error(await errorText(res))
      setNotice(connectionId === null
        ? `「${PURPOSE_LABEL[purpose]}」已解绑${purpose === 'chat' ? '，对话助手将回落环境配置' : purpose === 'homework_link' ? '，作业关联保持关闭' : '，该用途停用'}`
        : `「${PURPOSE_LABEL[purpose]}」已绑定连接`)
      reload()
    } catch (reason) {setError(reason instanceof Error ? reason.message : '分配失败')}
    finally {setBusy(false)}
  }

  async function importEnv() {
    if (!window.confirm('把 backend/.env 的模型配置导入为一条可编辑连接，并设为对话助手默认？')) return
    setBusy(true); setError(null)
    try {
      const res = await fetch(`${ENDPOINT}/import-env`, {method: 'POST'})
      if (!res.ok) throw new Error(await errorText(res))
      setNotice('环境配置已导入为连接（密钥已转入后端保存，界面只显示掩码）')
      reload()
    } catch (reason) {setError(reason instanceof Error ? reason.message : '导入失败')}
    finally {setBusy(false)}
  }

  const purposes = overview?.purposes ?? []
  const env = overview?.env_fallback

  return <Card>
    <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <CardTitle className="flex items-center gap-2"><Bot className="h-4 w-4 text-brand-500"/>AI 模型连接</CardTitle>
        <CardDescription>
          保存多个模型连接（Anthropic / OpenAI 兼容协议）并按功能分别指定：对话助手、试卷解析、作业关联、学情报告。
          密钥仅后端保存，界面只显示掩码；能力未经实测不承诺（未验证图像能力时不承诺处理试卷）；作业关联默认关闭。
          某用途未绑定连接时：对话助手回落 backend/.env 环境配置，其余用途视为未配置——绝不静默换用其他服务。
        </CardDescription>
      </div>
      <div className="flex items-center gap-2 print:hidden">
        {!editing && <Button type="button" variant="outline" size="sm" onClick={startCreate} disabled={loading || busy}><Plus className="h-4 w-4"/>新增连接</Button>}
        <Button type="button" variant="ghost" size="icon" aria-label="刷新 AI 模型连接" onClick={reload} disabled={busy}><RefreshCw className={`h-4 w-4${loading ? ' animate-spin' : ''}`}/></Button>
      </div>
    </CardHeader>
    <CardContent className="space-y-4">
      {loading ? <Skeleton className="h-40 w-full"/> : overview ? <>
        {/* 用途分配 */}
        <div className="rounded-lg border border-slate-200 bg-white">
          <div className="border-b border-slate-100 px-3 py-2 text-xs font-medium text-slate-500">按功能选择模型（用途分配）</div>
          <div className="divide-y divide-slate-100">
            {purposes.map(p => (
              <div key={p.purpose} className="flex flex-col gap-1 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0">
                  <p className="text-sm text-slate-700">
                    {p.label}
                    {p.resolvable ? (
                      p.source === 'db' ? <Badge variant="outline" className="ml-2 border-brand-300 text-brand-700">经绑定连接</Badge>
                        : <Badge variant="outline" className="ml-2">环境配置回退</Badge>
                    ) : p.connection_id ? (
                      <Badge variant="outline" className="ml-2 border-amber-300 text-amber-700">绑定连接不可用</Badge>
                    ) : p.purpose === 'homework_link' ? (
                      <Badge variant="secondary" className="ml-2">默认关闭</Badge>
                    ) : (
                      <Badge variant="secondary" className="ml-2">未配置</Badge>
                    )}
                  </p>
                  <p className="text-[10px] text-slate-400">
                    {p.resolvable ? `${p.provider} / ${p.model}` : PURPOSE_HINT[p.purpose]}
                    {p.purpose === 'paper_parse' && !p.image_verified ? '；未验证图像能力，不承诺处理试卷' : ''}
                  </p>
                </div>
                <select
                  aria-label={`${p.label}使用的模型连接`}
                  className="h-9 w-full rounded-md border border-slate-300 bg-white text-sm sm:w-64"
                  value={p.connection_id ?? ''}
                  disabled={busy}
                  onChange={e => void bindPurpose(p.purpose, e.target.value === '' ? null : Number(e.target.value))}
                >
                  <option value="">{p.purpose === 'homework_link' ? '关闭（不启用）' : '未绑定（未启用）'}</option>
                  {overview.connections.map(row => (
                    <option key={row.id} value={row.id}>{row.name}{row.enabled ? '' : '（已停用）'}</option>
                  ))}
                </select>
              </div>
            ))}
          </div>
        </div>

        {/* 环境回退状态 */}
        {env ? (
          <div className="flex flex-col gap-2 rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-xs text-slate-500">
              环境配置（backend/.env）：
              {env.available
                ? <span className="text-slate-700">{PROVIDER_LABEL[env.provider as Connection['provider']]} · {env.model} · 密钥 {env.api_key_masked || '已配置'}</span>
                : '未配置有效模型 Key'}
              。未导入时作为对话助手的回退；其他用途不使用环境配置。
            </p>
            {env.available && <Button type="button" variant="outline" size="sm" onClick={() => void importEnv()} disabled={busy}>导入为默认对话配置</Button>}
          </div>
        ) : null}

        {/* 连接列表 */}
        {overview.connections.length === 0 ? (
          <p className="rounded-lg border border-dashed border-slate-300 px-3 py-6 text-center text-sm text-slate-400">
            暂无模型连接。新增连接，或把环境配置导入为默认对话配置。
          </p>
        ) : (
          <div className="space-y-2">
            {overview.connections.map(row => (
              <div key={row.id} className={`rounded-lg border px-3 py-2 ${row.enabled ? 'border-slate-200 bg-white' : 'border-slate-200 bg-slate-50 opacity-75'}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium text-slate-800">{row.name}</span>
                  <Badge variant="outline">{PROVIDER_LABEL[row.provider]}</Badge>
                  {!row.enabled && <Badge variant="secondary">已停用</Badge>}
                  <span className="text-xs text-slate-500">{row.model}</span>
                  {row.base_url ? <span className="text-xs text-slate-400">{row.base_url}</span> : <span className="text-xs text-slate-300">官方地址</span>}
                  <span className="text-xs text-slate-500">密钥：{row.api_key_set ? row.api_key_masked : '未设置'}</span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-2">
                  <AbilityBadges abilities={row.abilities}/>
                  {row.bound_purposes.length > 0
                    ? <span className="text-[10px] text-slate-400">绑定用途：{row.bound_purposes.map(p => PURPOSE_LABEL[p as Purpose['purpose']] ?? p).join('、')}</span>
                    : <span className="text-[10px] text-slate-300">未分配用途</span>}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 print:hidden">
                  <select
                    aria-label={`测试「${row.name}」的能力项`}
                    className="h-8 rounded-md border border-slate-300 bg-white text-xs"
                    value={testChoice[row.id] ?? 'text'}
                    disabled={busy || !row.enabled}
                    onChange={e => setTestChoice({...testChoice, [row.id]: e.target.value as 'text' | 'image' | 'structured'})}
                  >
                    {CAPABILITY_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                  <Button type="button" variant="outline" size="sm" className="h-8"
                    disabled={busy || !row.enabled}
                    onClick={() => void testAbility(row, testChoice[row.id] ?? 'text')}>测试</Button>
                  <Button type="button" variant="outline" size="sm" className="h-8" onClick={() => startEdit(row)} disabled={busy}><Pencil className="h-3 w-3"/>编辑</Button>
                  <Button type="button" variant="outline" size="sm" className="h-8" onClick={() => void toggleEnabled(row)} disabled={busy}>
                    {row.enabled ? '停用' : '恢复'}
                  </Button>
                  <Button type="button" variant="outline" size="sm" className="h-8 text-rose-600 hover:text-rose-700"
                    onClick={() => void remove(row)} disabled={busy}>删除</Button>
                </div>
                {row.remark ? <p className="mt-1 text-[10px] text-slate-400">{row.remark}</p> : null}
              </div>
            ))}
          </div>
        )}

        {/* 新增 / 编辑表单 */}
        {editing ? (
          <div className="rounded-lg border border-brand-200 bg-brand-50/40 px-3 py-3">
            <p className="text-xs font-medium text-slate-500">{editing.mode === 'create' ? '新增模型连接' : '编辑模型连接（密钥留空 = 保持不变）'}</p>
            <div className="mt-2 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              <label className="space-y-1 text-xs text-slate-600">连接名称
                <Input className="h-9" value={form.name} maxLength={64} placeholder="如：主对话模型"
                  onChange={e => setForm({...form, name: e.target.value})}/>
              </label>
              <label className="space-y-1 text-xs text-slate-600">协议
                <select className="h-9 w-full rounded-md border border-slate-300 bg-white text-sm"
                  value={form.provider}
                  onChange={e => setForm({...form, provider: e.target.value as Connection['provider']})}>
                  <option value="anthropic">Anthropic 兼容</option>
                  <option value="openai">OpenAI 兼容</option>
                </select>
              </label>
              <label className="space-y-1 text-xs text-slate-600">模型名
                <Input className="h-9" value={form.model} maxLength={128} placeholder="如：claude-sonnet-4-6"
                  onChange={e => setForm({...form, model: e.target.value})}/>
              </label>
              <label className="space-y-1 text-xs text-slate-600">服务地址（留空 = 官方地址）
                <Input className="h-9" value={form.base_url} maxLength={255} placeholder="https://…（兼容服务含 /v1）"
                  onChange={e => setForm({...form, base_url: e.target.value})}/>
              </label>
              <label className="space-y-1 text-xs text-slate-600">密钥{editing.mode === 'edit' ? '（留空保持不变；仅后端保存，不回显）' : '（仅后端保存，不回显）'}
                <Input className="h-9" type="password" autoComplete="new-password" value={form.api_key} maxLength={512}
                  placeholder={editing.mode === 'edit' ? '留空保持不变' : 'sk-…'}
                  onChange={e => setForm({...form, api_key: e.target.value})}/>
              </label>
              <label className="space-y-1 text-xs text-slate-600">回答长度上限（仅 Anthropic 接口必填该接口，留空 = 16384）
                <Input className="h-9" type="number" min={1} value={form.max_tokens}
                  onChange={e => setForm({...form, max_tokens: e.target.value})}/>
              </label>
              <label className="space-y-1 text-xs text-slate-600 sm:col-span-2 lg:col-span-3">备注
                <Input className="h-9" value={form.remark} maxLength={200} placeholder="可选；如服务提供方"
                  onChange={e => setForm({...form, remark: e.target.value})}/>
              </label>
            </div>
            <div className="mt-3 flex gap-2">
              <Button type="button" size="sm" onClick={() => void save()} disabled={busy}>保存</Button>
              <Button type="button" variant="outline" size="sm" onClick={() => {setEditing(null); setError(null)}} disabled={busy}>取消</Button>
            </div>
          </div>
        ) : null}
      </> : null}
      {error && <p role="alert" className="flex items-center gap-2 text-sm text-amber-800"><AlertCircle className="h-4 w-4"/>{error} {!overview && <Button variant="outline" size="sm" onClick={reload}>重试</Button>}</p>}
      {notice && <p role="status" className="text-sm text-success-600">{notice}</p>}
    </CardContent>
  </Card>
}

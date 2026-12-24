import type { NoteScopeQuery, WorkspaceMode } from '@/lib/api-v1'
import { parsePositiveInt } from '@/lib/follow-up-sync'

export function isStudentReportPath(pathname: string | null): boolean {
  return pathname != null && /^\/(student|homeroom\/students)\/[^/]+\/(diagnosis-)?report\/?$/.test(pathname)
}

export function isTeachingStudentProfilePath(pathname: string | null): boolean {
  return pathname != null && /^\/student\/[^/]+\/?$/.test(pathname)
}

export function setTeachingProfileClass(search: URLSearchParams, teachingClassId: number | 'all'): void {
  if (teachingClassId === 'all') search.delete('teaching_class_id')
  else search.set('teaching_class_id', String(teachingClassId))
  search.delete('exam_key')
}

export function profileScope(
  mode: WorkspaceMode,
  filter: NoteScopeQuery,
  search: Pick<URLSearchParams, 'get'>,
): NoteScopeQuery {
  const year = parsePositiveInt(search.get('academic_year_id'))
  const sameYear = year == null || year === filter.academic_year_id
  return {
    academic_year_id: year ?? filter.academic_year_id,
    term_id: parsePositiveInt(search.get('term_id')) ??
      (sameYear ? filter.term_id : undefined),
    ...(mode === 'homeroom'
      ? { class_id: parsePositiveInt(search.get('class_id')) ?? (sameYear ? filter.class_id : undefined) }
      : { teaching_class_id: parsePositiveInt(search.get('teaching_class_id')) ?? (sameYear ? filter.teaching_class_id : undefined) }),
  }
}

export function updateProfileTermQuery(
  search: URLSearchParams,
  currentTermId: number | undefined,
  nextTermId: number | undefined,
): boolean {
  const hadUrlTerm = search.has('term_id')
  const clearExam = currentTermId !== nextTermId && search.has('exam_key')
  search.delete('term_id')
  if (clearExam) search.delete('exam_key')
  return hadUrlTerm || clearExam
}

export function teachingProfileTermFilter(scope: NoteScopeQuery, termId?: number) {
  return {
    academic_year_id: scope.academic_year_id,
    teaching_class_id: scope.teaching_class_id ?? ('all' as const),
    term_id: termId,
  }
}

export function studentProfileHref(
  mode: WorkspaceMode,
  personId: string | number,
  scope: NoteScopeQuery = {},
  examKey?: string | null,
) {
  const params = new URLSearchParams()
  for (const key of ['academic_year_id', 'term_id', mode === 'homeroom' ? 'class_id' : 'teaching_class_id'] as const) {
    if (scope[key] != null) params.set(key, String(scope[key]))
  }
  if (mode === 'teaching') params.set('ws', 'teaching')
  if (examKey) params.set('exam_key', examKey)
  const query = params.toString()
  const base = mode === 'homeroom' ? '/homeroom/students' : '/student'
  return `${base}/${encodeURIComponent(String(personId))}${query ? `?${query}` : ''}`
}

export interface StudentReportAnchor {
  examName: string | null
  sourceExamKey: string | null
}

export interface ParentPreviewNavigation {
  href: string
  anchor: StudentReportAnchor
}

// 跨路由时，先在当前标签页交接一次，再写入家长预览的浏览历史条目。
let pendingParentPreview: ParentPreviewNavigation | undefined

export function stageParentPreview(href: string, anchor?: StudentReportAnchor): void {
  pendingParentPreview = anchor ? { href, anchor } : undefined
}

export function takeParentPreview(href: string): ParentPreviewNavigation | undefined {
  const pending = pendingParentPreview
  pendingParentPreview = undefined
  return pending?.href === href ? pending : undefined
}

export function readStudentReportAnchor(search: Pick<URLSearchParams, 'get'>): StudentReportAnchor {
  const examName = search.get('exam_name') || null
  return { examName, sourceExamKey: search.get('exam_key') || examName }
}

export function studentReportHref(
  mode: WorkspaceMode,
  personId: string | number,
  scope: NoteScopeQuery,
  audience: 'parent' | 'teacher' = 'parent',
  anchor?: StudentReportAnchor,
) {
  const [path, search] = studentProfileHref(mode, personId, scope).split('?')
  const query = new URLSearchParams(search)
  if (audience === 'teacher') {
    query.set('audience', audience)
    if (anchor?.examName) query.set('exam_name', anchor.examName)
    if (anchor?.sourceExamKey && anchor.sourceExamKey !== anchor.examName) {
      query.set('exam_key', anchor.sourceExamKey)
    }
  }
  return `${path}/report${query.size ? `?${query}` : ''}`
}

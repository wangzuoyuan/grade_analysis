/**
 * 成绩分析导航、旧深链映射、常用区间预设与返回位置状态持久化（Issue #9）。
 *
 * - 班主任成绩页收敛为 4 个主入口：students（学生）、distribution（分布）、
 *   compare（对比）、followup（跟进，预留 B3 对接插槽）。
 * - 兼容历史 ?tab= 地址（averages/bands/duanwei/frequency/range/focus）。
 * - 无显式 tab 时：有学生成绩默认 students，仅官方质量表默认 compare。
 * - 支持在 sessionStorage 中保存筛选、页签、聚焦学生行与滚动位置，返回时恢复。
 */

export const HOMEROOM_PRIMARY_TABS = ['students', 'distribution', 'compare', 'followup'] as const
export type HomeroomPrimaryTab = (typeof HOMEROOM_PRIMARY_TABS)[number]

export type DistributionSource = 'official' | 'class'
export type DistributionSection = 'bands' | 'range' | 'frequency'
export type ScoreBasisMode = 'raw' | 'grade'

export interface LegacyTabResolution {
  tab: HomeroomPrimaryTab
  distSource?: DistributionSource
  distSection?: DistributionSection
}

export const LEGACY_TAB_MAP: Record<string, LegacyTabResolution> = {
  students: { tab: 'students' },
  distribution: { tab: 'distribution' },
  compare: { tab: 'compare' },
  followup: { tab: 'followup' },
  averages: { tab: 'compare' },
  bands: { tab: 'distribution', distSource: 'official', distSection: 'bands' },
  duanwei: { tab: 'distribution', distSource: 'class', distSection: 'bands' },
  frequency: { tab: 'distribution', distSection: 'frequency' },
  range: { tab: 'distribution', distSection: 'range' },
  focus: { tab: 'followup' },
}

/** 将 URL ?tab=（含旧 7 页签地址）映射到新的 4 入口与子视图；非法/缺省返回 null。 */
export function resolveLegacyHomeroomTab(rawTab: string | null | undefined): LegacyTabResolution | null {
  if (!rawTab) return null
  return LEGACY_TAB_MAP[rawTab] ?? null
}

/** 无显式 tab 时的默认入口：有成绩默认学生，仅官方质量表默认对比。 */
export function resolveDefaultHomeroomTab({
  hasStudents,
  hasClassAverages,
}: {
  hasStudents: boolean
  hasClassAverages: boolean
}): HomeroomPrimaryTab {
  if (hasStudents) return 'students'
  if (hasClassAverages) return 'compare'
  return 'students'
}

export interface RangePreset {
  id: string
  label: string
  min: number
  max: number
}

export interface BandThresholdConfig {
  high_score_max: number
  critical_min: number
  critical_max: number
  weak_min: number
}

/** 排名 / 年级前% / 等级分常用区间预设（两成绩页共用）。 */
export function rangePresetsForKind(
  kind: 'total_rank' | 'subject_percentile' | 'subject_grade_score',
  config?: BandThresholdConfig | null,
): RangePreset[] {
  if (kind === 'total_rank') {
    const hi = config?.high_score_max ?? 80
    const critMin = config?.critical_min ?? 400
    const critMax = config?.critical_max ?? 500
    const weakMin = config?.weak_min ?? 501
    const presets: RangePreset[] = [
      { id: 'top', label: `前 ${String(hi)} 名`, min: 1, max: hi },
    ]
    if (critMin > hi + 1) {
      presets.push({
        id: 'middle',
        label: `${String(hi + 1)}–${String(critMin - 1)} 名（其他有名次）`,
        min: hi + 1,
        max: critMin - 1,
      })
    }
    presets.push(
      { id: 'critical', label: `${String(critMin)}–${String(critMax)} 名（临界）`, min: critMin, max: critMax },
      { id: 'weak', label: `${String(weakMin)} 名以后`, min: weakMin, max: 9999 },
    )
    return presets
  }
  if (kind === 'subject_percentile') {
    return [
      { id: 'top10', label: '前 10%', min: 0, max: 10 },
      { id: 'top20', label: '前 20%', min: 0, max: 20 },
      { id: 'top30', label: '前 30%', min: 0, max: 30 },
      { id: 'top50', label: '前 50%', min: 0, max: 50 },
      { id: 'bottom20', label: '后 20%', min: 80, max: 100 },
    ]
  }
  return [
    { id: 'grade-a', label: 'A+/A（67–70）', min: 67, max: 70 },
    { id: 'grade-bplus', label: 'B+ 以上（64–70）', min: 64, max: 70 },
    { id: 'grade-b', label: 'B 段（B+/B/B-，58–64）', min: 58, max: 64 },
    { id: 'grade-c', label: 'C 段（C+/C/C-，49–55）', min: 49, max: 55 },
    { id: 'grade-de', label: 'D/E 段（D+/D/E，40–46）', min: 40, max: 46 },
  ]
}

export interface ActiveBandFilter {
  label: string
  personIds: string[]
  sourceTab: HomeroomPrimaryTab | 'bands'
  sourceSection?: DistributionSection
  returnScrollY?: number
}

export interface ScoresPersistedState {
  exam: string | null
  tab?: HomeroomPrimaryTab
  distSource?: DistributionSource
  distSection?: DistributionSection
  scoreBasis?: ScoreBasisMode
  bandWidth?: number
  activeBandFilter?: ActiveBandFilter | null
  focusedPersonId?: string | null
  scrollY?: number
  tableScrollTop?: number
  returnPending?: boolean
  returnHistoryKey?: string | null
  savedAt?: number
}

const HISTORY_RESTORE_KEY_FIELD = '__scoresRestoreKey'

/** 将当前浏览器历史记录条目标记为“返回恢复锚点”，返回唯一键。
 *  只有按浏览器后退回到该条历史记录时 isScoresHistoryReturn 才为 true；
 *  从档案主动打开 ?exam=B 等新链接会进入新的历史条目，不会误恢复旧考试与筛选。 */
export function markScoresHistoryReturn(): string | null {
  if (typeof window === 'undefined' || !window.history?.replaceState) return null
  try {
    const currentState =
      window.history.state && typeof window.history.state === 'object'
        ? (window.history.state as Record<string, unknown>)
        : {}
    const existing = currentState[HISTORY_RESTORE_KEY_FIELD]
    const key =
      typeof existing === 'string' && existing.length > 0
        ? existing
        : `sr_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`
    window.history.replaceState({ ...currentState, [HISTORY_RESTORE_KEY_FIELD]: key }, '')
    return key
  } catch {
    return null
  }
}

/** 判断当前到达页面是否为离开时的那条浏览器历史记录。 */
export function isScoresHistoryReturn(saved: ScoresPersistedState | null | undefined): boolean {
  if (!saved?.returnHistoryKey || typeof window === 'undefined') return false
  try {
    const currentState =
      window.history.state && typeof window.history.state === 'object'
        ? (window.history.state as Record<string, unknown>)
        : null
    return currentState?.[HISTORY_RESTORE_KEY_FIELD] === saved.returnHistoryKey
  } catch {
    return false
  }
}

function storageKey(mode: 'homeroom' | 'teaching', scopeSig: string): string {
  return `exam_tracker_scores_state_v1:${mode}:${scopeSig}`
}

export function saveScoresState(
  mode: 'homeroom' | 'teaching',
  scopeSig: string,
  state: ScoresPersistedState,
): void {
  if (typeof window === 'undefined') return
  try {
    window.sessionStorage.setItem(
      storageKey(mode, scopeSig),
      JSON.stringify({ ...state, savedAt: Date.now() }),
    )
  } catch {
    // 隐私模式或存储配额受限时静默忽略
  }
}

export function loadScoresState(
  mode: 'homeroom' | 'teaching',
  scopeSig: string,
): ScoresPersistedState | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.sessionStorage.getItem(storageKey(mode, scopeSig))
    if (!raw) return null
    const parsed = JSON.parse(raw) as ScoresPersistedState
    if (parsed && typeof parsed === 'object') return parsed
    return null
  } catch {
    return null
  }
}

/** 根据实际满分与段宽生成分数段标签：顶段显示 [low, ceiling] 或 [low, +∞)。 */
export function formatScoreBandLabel(
  low: number,
  high: number | null,
  fullScore?: number | null,
): string {
  const edge = (n: number) => (Number.isInteger(n) ? String(n) : String(n))
  if (high == null) {
    return fullScore != null && fullScore > low
      ? `[${edge(low)}, ${edge(fullScore)}]`
      : `[${edge(low)}, +∞)`
  }
  return `[${edge(low)}, ${edge(high)})`
}

/** 从配对对比表点击学生跳转「学生」明细页时的状态决策：
 *  1) 始终切换到配对对比的目标场（examB），避免顶栏停留在其他场次找不到人；
 *  2) 若目标场发生变化，或原分段筛选不包含该学生，清空旧分段筛选以免隐藏目标学生。 */
export function resolvePairedStudentJump({
  personId,
  targetExamKey,
  currentExam,
  activeBandFilter,
}: {
  personId: string
  targetExamKey?: string | null
  currentExam: string | null
  activeBandFilter: ActiveBandFilter | null
}): {
  nextExam: string | null
  nextFilter: ActiveBandFilter | null
  examChanged: boolean
  filterCleared: boolean
} {
  const nextExam =
    targetExamKey && targetExamKey.length > 0 ? targetExamKey : currentExam
  const examChanged = nextExam !== currentExam
  const excludesPerson =
    activeBandFilter != null && !activeBandFilter.personIds.includes(personId)
  const filterCleared = activeBandFilter != null && (examChanged || excludesPerson)
  return {
    nextExam,
    nextFilter: filterCleared ? null : activeBandFilter,
    examChanged,
    filterCleared,
  }
}

export interface PairedExamOption {
  exam_key?: string
  exam_name: string
  exam_date: string | null
}

/** 考试稳定标识：优先使用后端生成的 exam_key，缺省回退 exam_name。 */
export function examStableKey(e: Pick<PairedExamOption, 'exam_key' | 'exam_name'>): string {
  return e.exam_key ?? e.exam_name
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/

function normalizedIsoDate(raw: string | null | undefined): string | null {
  if (!raw) return null
  const head = raw.slice(0, 10)
  return ISO_DATE_RE.test(head) ? head : null
}

/**
 * 比较两场考试的日期先后：
 * - -1 表示 a 早于 b；
 * -  1 表示 a 晚于 b；
 * -  0 表示同日；
 * - null 表示至少一场缺少标准日期，无法仅凭日期判定先后。
 */
export function compareExamChronology(
  a: Pick<PairedExamOption, 'exam_date'>,
  b: Pick<PairedExamOption, 'exam_date'>,
): -1 | 0 | 1 | null {
  const ad = normalizedIsoDate(a.exam_date)
  const bd = normalizedIsoDate(b.exam_date)
  if (!ad || !bd) return null
  if (ad < bd) return -1
  if (ad > bd) return 1
  return 0
}

/**
 * 为「两次考试对比」生成默认的前/后考试配对，保证前一次不晚于后一次：
 * - 将考试按日期降序排列（最新在前，无日期排在最后）；
 * - 若当前选中考试前面还有更早考试，则默认「前一次 = 上一场，后一次 = 当前场」；
 * - 若当前选中考试本身已是最早一场，则默认「前一次 = 当前场，后一次 = 紧邻的下一场」，避免倒序。
 */
export function resolveDefaultPairedExams(
  exams: ReadonlyArray<PairedExamOption>,
  selectedExam: string | null,
): { examA: string | null; examB: string | null } {
  if (exams.length < 2) return { examA: null, examB: null }
  const indexed = exams.map((exam, index) => ({ exam, index }))
  indexed.sort((left, right) => {
    const ld = normalizedIsoDate(left.exam.exam_date)
    const rd = normalizedIsoDate(right.exam.exam_date)
    if (ld && rd) {
      if (ld !== rd) return rd.localeCompare(ld)
      return left.index - right.index
    }
    if (ld && !rd) return -1
    if (!ld && rd) return 1
    return left.index - right.index
  })
  const ordered = indexed.map((item) => item.exam)
  const foundIdx = selectedExam
    ? ordered.findIndex((e) => examStableKey(e) === selectedExam)
    : -1
  const idx = foundIdx >= 0 ? foundIdx : 0
  if (idx + 1 < ordered.length) {
    return {
      examA: examStableKey(ordered[idx + 1]),
      examB: examStableKey(ordered[idx]),
    }
  }
  return {
    examA: examStableKey(ordered[idx]),
    examB: examStableKey(ordered[idx - 1]),
  }
}

/**
 * 过滤两次考试下拉选项，禁止把晚于后一次的考试选作前一次，或把早于前一次的考试选作后一次。
 * 若某场考试缺少日期或与对比场同日，则仍保留供教师核对选择。
 */
export function filterPairedExamOptions<T extends PairedExamOption>(
  exams: ReadonlyArray<T>,
  examA: string | null,
  examB: string | null,
): { examAOptions: T[]; examBOptions: T[] } {
  const objA = examA ? exams.find((e) => examStableKey(e) === examA) ?? null : null
  const objB = examB ? exams.find((e) => examStableKey(e) === examB) ?? null : null
  const examAOptions = exams.filter((e) => {
    if (examStableKey(e) === examB) return false
    if (objB && compareExamChronology(e, objB) === 1) return false
    return true
  })
  const examBOptions = exams.filter((e) => {
    if (examStableKey(e) === examA) return false
    if (objA && compareExamChronology(e, objA) === -1) return false
    return true
  })
  return { examAOptions, examBOptions }
}

/** 判断所选「前一次考试」是否严格晚于「后一次考试」。 */
export function isReversePairedExamOrder(
  exams: ReadonlyArray<PairedExamOption>,
  examA: string | null,
  examB: string | null,
): boolean {
  if (!examA || !examB) return false
  const objA = exams.find((e) => examStableKey(e) === examA)
  const objB = exams.find((e) => examStableKey(e) === examB)
  if (!objA || !objB) return false
  return compareExamChronology(objA, objB) === 1
}

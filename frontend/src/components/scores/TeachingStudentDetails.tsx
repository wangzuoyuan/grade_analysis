import Link from 'next/link'
import type { TeachingStudentRow } from '@/lib/api-v1'
import { workspaceHref } from '@/lib/workspace'
import { cn } from '@/lib/utils'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { qualityNumber, qualityPercent } from '@/lib/teaching-score-display'

/** 表头吸顶 + 姓名/班级冻结列（2026-10-22 表格尺寸规划）：滚动交还外层
 *  max-h 容器（wrapperClassName=overflow-visible），本组件只负责粘性。
 *  Issue #9：支持聚焦行定位（data-person-id + focusedPersonId 高亮）与点击回传。 */
export function TeachingStudentDetails({
  rows,
  grade,
  isCore = false,
  focusedPersonId,
  onSelectStudent,
  scoreBasis = 'raw',
}: {
  rows: TeachingStudentRow[]
  grade: number | null
  isCore?: boolean
  focusedPersonId?: string | null
  onSelectStudent?: (personId: string) => void
  scoreBasis?: 'raw' | 'grade'
}) {
  const showPercentile = isCore || grade === 1 || grade == null
  const showGrade = !isCore && grade !== 1
  return <Table wrapperClassName="overflow-visible" className="whitespace-nowrap" aria-label="学生成绩明细">
    <TableHeader><TableRow>
      {/* 冻结列表头 z 须高于滑动表头（同排 th 统一 z-20 时按 DOM 序绘制，排最前的冻结格会被后画的滑动格盖住） */}
      <TableHead className="sticky left-0 z-30 w-20 bg-white">姓名</TableHead><TableHead className="sticky left-20 z-30 w-24 bg-white">班级</TableHead><TableHead className={cn('sticky top-0 z-20 bg-white text-right', scoreBasis === 'raw' && 'font-semibold text-brand-700')}>原始分</TableHead>
      {showGrade && <><TableHead className={cn('sticky top-0 z-20 bg-white text-right', scoreBasis === 'grade' && 'font-semibold text-brand-700')}>等级分</TableHead><TableHead className="sticky top-0 z-20 bg-white">等级</TableHead></>}
      {showPercentile && <><TableHead className="sticky top-0 z-20 bg-white text-right">学籍排名</TableHead><TableHead className="sticky top-0 z-20 bg-white text-right">年级百分比</TableHead></>}
      <TableHead className="sticky top-0 z-20 bg-white text-right">范围内名次</TableHead>
    </TableRow></TableHeader>
    <TableBody>{rows.map(s => {
      const pid = String(s.person_id)
      const isFocused = focusedPersonId === pid
      return <TableRow key={pid} data-person-id={pid} className={cn(isFocused && 'bg-brand-50/70 ring-1 ring-inset ring-brand-200')}>
        <TableCell className={cn('sticky left-0 z-10 w-20 bg-white font-medium', isFocused && 'bg-brand-50/70')}><Link href={workspaceHref(`/student/${encodeURIComponent(pid)}`, 'teaching')}
          onClick={() => onSelectStudent?.(pid)}
          className="rounded-sm text-brand-700 underline decoration-brand-200 underline-offset-4 hover:text-brand-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500"
          title="查看个人档案与成绩趋势">{s.name ?? '（未命名）'}</Link></TableCell>
        <TableCell className={cn('sticky left-20 z-10 w-24 bg-white', isFocused && 'bg-brand-50/70')}>{s.class_label ?? '—'}</TableCell><TableCell className={cn('text-right tabular-nums', scoreBasis === 'raw' && 'font-medium text-slate-900')}>{qualityNumber(s.score)}</TableCell>
        {showGrade && <><TableCell className={cn('text-right tabular-nums', scoreBasis === 'grade' && 'font-medium text-brand-700')}>{qualityNumber(s.grade_score)}</TableCell><TableCell>{s.grade_label ?? '—'}</TableCell></>}
        {showPercentile && <><TableCell className="text-right tabular-nums">{qualityNumber(s.xueji_rank, 0)}</TableCell><TableCell className="text-right tabular-nums">{qualityPercent(s.grade_percentile)}</TableCell></>}
        <TableCell className="text-right tabular-nums">{qualityNumber(s.rank, 0)}</TableCell>
      </TableRow>
    })}</TableBody>
  </Table>
}

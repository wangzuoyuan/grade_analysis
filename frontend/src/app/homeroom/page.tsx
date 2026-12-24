import { HomeroomOverview } from './overview'
import { HomeroomActionSummaryCard, HomeroomActionSummaryProvider } from './action-summary'
import { HomeroomDiagnosisOverviewCard } from '@/components/student/DiagnosisCard'
import { HomeroomUnifiedAttentionQueue } from '@/components/dashboard/HomeroomUnifiedAttentionQueue'

export const metadata = {
  title: '班主任工作台 · 学情追踪',
}

export default function HomeroomPage() {
  return (
    <HomeroomActionSummaryProvider>
      <div className="space-y-6">
        {/* P2-C2 行动首页：优先关注列表置顶（姓名+理由+直达学生页），随后趋势/结构/作业/待办摘要 */}
        <HomeroomActionSummaryCard />
        {/* B3 (#10) 统一关注队列：按人合并来源、区分人数与记录数、支持暂缓/核实/手动补选/表扬/多目标跟进 */}
        <HomeroomUnifiedAttentionQueue />
        <HomeroomOverview />
        {/* P1-B4 纵向切片：班级学情类型分布卡（与学生页诊断卡、AI 工具同一数据源） */}
        <HomeroomDiagnosisOverviewCard />
      </div>
    </HomeroomActionSummaryProvider>
  )
}

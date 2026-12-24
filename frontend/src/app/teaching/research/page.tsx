import { Suspense } from 'react'
import { ResearchView } from '@/components/research/ResearchView'

export const metadata = {
  title: '教学关注回看与复查 · 学情追踪',
}

export default function TeachingResearchPage() {
  return (
    <Suspense fallback={<div className="p-6 text-sm text-slate-500">正在加载复查页…</div>}>
      <ResearchView />
    </Suspense>
  )
}

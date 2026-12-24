'use client'

import { useWorkspace } from '@/lib/workspace'
import { AlertFeedbackSlot } from './AlertFeedbackSlot'
import { UnifiedAttentionQueue } from './UnifiedAttentionQueue'

export function HomeroomUnifiedAttentionQueue() {
  const { mode, filter, scope } = useWorkspace()
  if (mode !== 'homeroom' || !scope) return null
  const scopeQuery = {
    academic_year_id:
      typeof filter.academic_year_id === 'number' ? filter.academic_year_id : undefined,
    class_id: typeof filter.class_id === 'number' ? filter.class_id : undefined,
  }
  return (
    <UnifiedAttentionQueue
      mode="homeroom"
      scopeQuery={scopeQuery}
      renderFeedbackSlot={(item) => (
        <AlertFeedbackSlot mode="homeroom" scopeQuery={scopeQuery} item={item} />
      )}
    />
  )
}

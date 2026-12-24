import { redirect } from 'next/navigation'

export default function HomeroomStudentIndexPage({ params, searchParams }: {
  params: { id: string }
  searchParams: Record<string, string | undefined>
}) {
  const query = new URLSearchParams({ person_id: params.id })
  for (const key of ['academic_year_id', 'class_id', 'term_id', 'exam_key']) {
    const value = searchParams[key]
    if (typeof value === 'string') query.set(key, value)
  }
  redirect(`/homeroom/profile?${query.toString()}`)
}

import { redirect } from 'next/navigation'
import { profileScope, readStudentReportAnchor, studentReportHref } from '@/lib/student-profile'

export default function Page({ params, searchParams }: {
  params: { id: string }
  searchParams: Record<string, string | undefined>
}) {
  const query = { get: (key: string) => searchParams[key] ?? null }
  redirect(studentReportHref('teaching', params.id, profileScope('teaching', {}, query), 'teacher', readStudentReportAnchor(query)))
}

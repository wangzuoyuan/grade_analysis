import { ExternalAiParsePanel } from '@/components/paper/ExternalAiParsePanel'
import { InAppPaperParsePanel } from '@/components/paper/InAppPaperParsePanel'
import { PaperParseWorkspace } from '@/components/paper/PaperParseWorkspace'

export const metadata = {
  title: '试卷解析 · 双通道（外部 AI / 系统内解析） · 学情追踪',
}

export default function TeachingPaperParsePage() {
  return (
    <PaperParseWorkspace
      externalPanel={<ExternalAiParsePanel />}
      inAppPanel={<InAppPaperParsePanel />}
    />
  )
}

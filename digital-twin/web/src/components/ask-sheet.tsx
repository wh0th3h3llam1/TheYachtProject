import { useState } from "react"
import { ThinkingOrb } from "thinking-orbs"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { ask } from "@/lib/api"
import { LABELS } from "@/lib/types"
import { useTwin } from "@/store"

/** Ask the twin: one button in the top bar, opens over whatever you were watching. */
export function AskSheet() {
  const open = useTwin((s) => s.askOpen)
  const setOpen = useTwin((s) => s.setAsk)
  const lead = useTwin((s) => s.incidents[0])
  const [q, setQ] = useState("")
  const [thinking, setThinking] = useState(false)
  const [answers, setAnswers] = useState<{ q: string; a: string }[]>([])
  const suggestions = lead
    ? [`What did ${lead.camera.toUpperCase()} see first?`, `Why is there a ${LABELS[lead.cls].toLowerCase()} alarm?`, "What do I shut first?"]
    : ["Any open alarms?", "How did the port main run in the last hour?", "Which cameras are online?"]

  async function send(question: string) {
    if (!question.trim()) return
    setQ("")
    setThinking(true)
    const a = await ask(question)
    setThinking(false)
    setAnswers((x) => [{ q: question, a }, ...x])
  }

  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetContent className="flex w-full flex-col gap-4 sm:max-w-md">
        <SheetHeader>
          <SheetTitle>Ask the twin</SheetTitle>
          <SheetDescription>Claude reads the twin's database before it answers.</SheetDescription>
        </SheetHeader>
        <div className="flex items-start gap-3 px-4">
          <ThinkingOrb state={thinking ? "searching" : "breathing"} size={64} theme="dark" color="#ff9a1f" />
          <p className="text-sm text-muted-foreground">{thinking ? "Reading the alarm log and camera events…" : lead ? `There's an open ${LABELS[lead.cls].toLowerCase()} alarm. Ask me about it.` : "Ask about any camera, sensor or alarm."}</p>
        </div>
        <div className="flex flex-col gap-2 px-4">
          {suggestions.map((s) => <Button key={s} variant="outline" className="justify-start whitespace-normal text-left" onClick={() => void send(s)}>{s}</Button>)}
        </div>
        <form className="px-4" onSubmit={(e) => { e.preventDefault(); void send(q) }}>
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask a question" aria-label="Ask a question" />
        </form>
        <div className="flex-1 space-y-4 overflow-auto px-4 pb-4">
          {answers.map((x, i) => (
            <div key={i} className="space-y-1">
              <div className="text-sm font-medium">{x.q}</div>
              <p className="text-sm whitespace-pre-wrap text-muted-foreground">{x.a}</p>
            </div>
          ))}
        </div>
      </SheetContent>
    </Sheet>
  )
}

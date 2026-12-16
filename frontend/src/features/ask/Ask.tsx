import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useChat } from '@ai-sdk/react'
import { DefaultChatTransport, type UIMessage } from 'ai'
import { ArrowUp, ChevronRight, Lightbulb, Mic, Plus, RotateCcw, Square } from 'lucide-react'
import { Streamdown } from 'streamdown/core'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { apiPath } from '@/subscriptions'
import { greeting, pick, steps, thinkingWords } from './ask-copy'
import { useDictation } from './use-dictation'

const transport = new DefaultChatTransport({
  api: apiPath('/assistant/chat'),
  body: () => ({ context: { timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, local_time: new Date().toLocaleString() } }),
})

const suggestions = [
  'Do we have any risky forecasted items right now?',
  'Which Azure resources cost the most this month?',
  'Which deployments are estimated above $50 a month?',
  'How accurate are the Azure forecasts?',
  'What renews in the next 30 days?',
  'Where can we save money before renewals?',
]

type Timing = Record<string, { start: number; end?: number }>
const seconds = (ms: number) => `${Math.max(1, Math.round(ms / 1000))}s`

/** Rotating words while nothing more specific is known, like Claude's "Thinking", "Pondering"... */
function useThinkingWord(active: boolean) {
  const [word, setWord] = useState(() => pick(thinkingWords))
  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setWord(current => pick(thinkingWords.filter(item => item !== current))), 2200)
    return () => clearInterval(timer)
  }, [active])
  return word
}

function useElapsed(since: number | undefined, active: boolean) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setNow(Date.now()), 500)
    return () => clearInterval(timer)
  }, [active])
  return since ? now - since : 0
}

const reasoningTitle = (text: string) => text.match(/^\*\*(.+?)\*\*/)?.[1]
const reasoningBody = (text: string) => text.replace(/^\*\*.+?\*\*\s*/, '')

/** The collapsible line above an answer: what Ask is doing now, and afterwards the steps it took. */
function Activity({ message, active, timing }: { message?: UIMessage; active: boolean; timing: Timing }) {
  const [open, setOpen] = useState(false)
  const parts = (message?.parts ?? []).filter(part => part.type === 'reasoning' || part.type === 'dynamic-tool')
  const started = message ? timing[message.id]?.start : Date.now()
  const elapsed = useElapsed(started, active)
  const word = useThinkingWord(active)
  const running = [...parts].reverse().find(part => part.type === 'dynamic-tool' && part.state !== 'output-available')
  const lastReasoning = [...parts].reverse().find(part => part.type === 'reasoning')
  const title = lastReasoning?.type === 'reasoning' ? reasoningTitle(lastReasoning.text) : undefined
  const hasText = message?.parts.some(part => part.type === 'text' && part.text)
  if (!active && !parts.length) return null

  const doneSteps = parts.filter(part => part.type === 'dynamic-tool').map(part => part.type === 'dynamic-tool' ? steps(part.toolName)[1] : '')
  const label = active && !hasText
    ? running?.type === 'dynamic-tool' ? steps(running.toolName)[0] : title ?? word
    : title ?? (doneSteps.length ? doneSteps.join(', ') : 'Thought it through')
  const total = message && timing[message.id]?.end ? timing[message.id].end! - timing[message.id].start : elapsed

  return <div className="ask-activity">
    <button type="button" className="ask-activity-head" onClick={() => setOpen(value => !value)} disabled={!parts.length} aria-expanded={open}>
      {active && !hasText && <span className="ask-dots" aria-hidden="true"><i /><i /><i /></span>}
      <span className={active && !hasText ? 'ask-shimmer' : undefined}>{label}</span>
      {(active || total > 0) && <span className="muted">{seconds(total)}</span>}
      {parts.length > 0 && <ChevronRight size={14} className={open ? 'rotate-90 transition-transform' : 'transition-transform'} />}
    </button>
    {open && <ol className="ask-steps">
      {parts.map((part, index) => {
        if (part.type === 'reasoning') {
          return <li key={index}><strong>{reasoningTitle(part.text) ?? 'Thinking'}</strong><p>{reasoningBody(part.text)}</p></li>
        }
        if (part.type !== 'dynamic-tool') return null
        const span = timing[part.toolCallId]
        const done = part.state === 'output-available'
        return <li key={index}><strong>{steps(part.toolName)[done ? 1 : 0]}</strong>
          {span?.end && <span className="muted"> · {seconds(span.end - span.start)}</span>}</li>
      })}
    </ol>}
  </div>
}

function Reply({ message, active, timing }: { message: UIMessage; active: boolean; timing: Timing }) {
  const text = message.parts.filter(part => part.type === 'text').map(part => part.type === 'text' ? part.text : '').join('')
  const sources = new Map<string, string>()
  for (const part of message.parts) {
    if (part.type !== 'dynamic-tool' || part.state !== 'output-available') continue
    const result = part.output as { source?: { href?: unknown; label?: unknown }; error?: unknown } | null
    const evidence = result?.source
    if (result?.error || typeof evidence?.href !== 'string' || typeof evidence.label !== 'string') continue
    if (/^#(?:overview|cloud|predictive-analytics|integrations|renewals|subscriptions)(?:\/[a-z0-9-]+)*$/.test(evidence.href)) {
      sources.set(evidence.href, evidence.label)
    }
  }
  return <div className="ask-reply">
    <Activity message={message} active={active} timing={timing} />
    {text && <Streamdown className="ask-markdown" isAnimating={active} controls={false}>{text}</Streamdown>}
    {!active && sources.size > 0 && <nav className="flex flex-wrap gap-x-4 gap-y-2" aria-label="Answer sources">
      {[...sources].map(([href, label]) => <a className="text-button" key={href} href={href}>{label}</a>)}
    </nav>}
  </div>
}

function Composer({ value, setValue, onSend, busy, onStop, compact, onNew }: {
  value: string; setValue: (value: string) => void; onSend: (text: string) => void; busy: boolean; onStop: () => void
  compact: boolean; onNew: () => void
}) {
  const dictation = useDictation(value, setValue)
  const [ideas, setIdeas] = useState(false)
  const input = useRef<HTMLTextAreaElement>(null)
  useEffect(() => { input.current?.focus() }, [busy])
  const submit = (event: FormEvent) => { event.preventDefault(); dictation.stop(); onSend(value) }
  return <form className="ask-input" onSubmit={submit}>
    <textarea ref={input} value={value} rows={compact ? 1 : 2} placeholder={dictation.listening ? 'Listening…' : compact ? 'Reply to Ask' : 'Ask about spend, forecasts, deployments or renewals'}
      aria-label="Question" maxLength={1000} onChange={event => setValue(event.target.value)}
      onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); dictation.stop(); onSend(value) } }} />
    <div className="ask-input-bar">
      {compact && <Popover open={ideas} onOpenChange={setIdeas}>
        <Tooltip><TooltipTrigger render={<PopoverTrigger render={<Button type="button" variant="ghost" size="icon-sm" aria-label="Suggested questions" />} />}><Lightbulb /></TooltipTrigger>
          <TooltipContent>Suggested questions</TooltipContent></Tooltip>
        <PopoverContent side="top" align="start" className="w-80 p-1">
          {suggestions.map(text => <button key={text} type="button" className="ask-suggestion-row" onClick={() => { setIdeas(false); onSend(text) }}>{text}</button>)}
        </PopoverContent>
      </Popover>}
      {compact && <Tooltip><TooltipTrigger render={<Button type="button" variant="ghost" size="icon-sm" aria-label="New chat" onClick={onNew} disabled={busy} />}><Plus /></TooltipTrigger>
        <TooltipContent>New chat</TooltipContent></Tooltip>}
      <span className="flex-1" />
      {dictation.supported && <Tooltip><TooltipTrigger render={<Button type="button" variant="ghost" size="icon-sm" aria-label={dictation.listening ? 'Stop dictation' : 'Dictate'}
        aria-pressed={dictation.listening} className={dictation.listening ? 'ask-mic-on' : undefined} onClick={dictation.toggle} />}><Mic /></TooltipTrigger>
        <TooltipContent>{dictation.listening ? 'Stop dictation' : 'Dictate'}</TooltipContent></Tooltip>}
      {busy
        ? <Button type="button" size="icon-sm" variant="outline" aria-label="Stop" onClick={onStop}><Square /></Button>
        : <Button type="submit" size="icon-sm" aria-label="Send" disabled={!value.trim()}><ArrowUp /></Button>}
    </div>
    {dictation.error && <p className="ask-mic-error">{dictation.error}</p>}
  </form>
}

/** Ask questions about what The Zig pays for. Answers come only from the workspace's own data. */
export function Ask({ name }: { name: string }) {
  const { messages, sendMessage, status, stop, error, regenerate, setMessages } = useChat({ transport })
  const [input, setInput] = useState('')
  const timing = useRef<Timing>({}).current
  const end = useRef<HTMLDivElement>(null)
  const busy = status === 'submitted' || status === 'streaming'
  const hello = useMemo(() => greeting(name.split(' ')[0]), [name])
  const starters = suggestions.slice(0, 4)

  // Remember when each reply and each lookup started and finished, for the step timings.
  const last = messages.at(-1)
  if (last?.role === 'assistant') {
    timing[last.id] ??= { start: Date.now() }
    if (!busy) timing[last.id].end ??= Date.now()
    for (const part of last.parts) {
      if (part.type !== 'dynamic-tool') continue
      timing[part.toolCallId] ??= { start: Date.now() }
      if (part.state === 'output-available') timing[part.toolCallId].end ??= Date.now()
    }
  }

  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [messages, status])

  function ask(text: string) {
    const question = text.trim()
    if (!question || busy) return
    void sendMessage({ text: question })
    setInput('')
  }
  const composer = (compact: boolean) => <Composer value={input} setValue={setInput} onSend={ask} busy={busy} onStop={() => void stop()}
    compact={compact} onNew={() => { setMessages([]); setInput('') }} />

  if (!messages.length) {
    return <section className="ask-home">
      <h1 className="ask-greeting"><span className="ask-mark" aria-hidden="true">Z</span>{hello}</h1>
      {composer(false)}
      <div className="ask-suggestions">{starters.map(text => <button key={text} type="button" onClick={() => ask(text)}>{text}</button>)}</div>
    </section>
  }

  return <section className="ask">
    <div className="ask-thread">
      {messages.map((message, index) => message.role === 'user'
        ? <div className="ask-user" key={message.id}>{message.parts.map((part, i) => part.type === 'text' ? <p key={i}>{part.text}</p> : null)}</div>
        : <Reply key={message.id} message={message} timing={timing} active={busy && index === messages.length - 1} />)}
      {busy && last?.role !== 'assistant' && <div className="ask-reply"><Activity active timing={timing} /></div>}
      {error && <div className="notice error" role="alert">Ask couldn't answer just now.
        <button className="text-button" onClick={() => void regenerate()}><RotateCcw size={14} /> Try again</button></div>}
      <div ref={end} />
    </div>
    <div className="ask-composer">{composer(true)}</div>
  </section>
}

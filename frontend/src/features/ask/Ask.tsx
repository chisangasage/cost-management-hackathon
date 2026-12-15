import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useChat } from '@ai-sdk/react'
import { DefaultChatTransport, type UIMessage } from 'ai'
import { ArrowUp, Check, LoaderCircle, RotateCcw, Square } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { apiBase, authHeader } from '@/lib/auth'

const transport = new DefaultChatTransport({ api: `${apiBase}/assistant/chat`, headers: () => authHeader() })

const suggestions = [
  'What renews in the next 30 days?',
  'Where can we save money before renewals?',
  'Who still holds Teams Enterprise seats?',
  'What did we spend last month, by provider?',
]
const lookups: Record<string, string> = {
  find_subscriptions: 'Subscriptions', upcoming_renewals: 'Renewals', savings: 'Savings', seat_holders: 'Seat holders', monthly_spend: 'Spend',
}

function Message({ message }: { message: UIMessage }) {
  if (message.role === 'user') {
    return <div className="ask-user">{message.parts.map((part, index) => part.type === 'text' ? <p key={index}>{part.text}</p> : null)}</div>
  }
  return <div className="ask-reply">
    {message.parts.map((part, index) => {
      if (part.type === 'dynamic-tool') {
        const done = part.state === 'output-available'
        return <span className="ask-lookup" key={index}>{done ? <Check size={12} /> : <LoaderCircle size={12} className="animate-spin" />} {lookups[part.toolName] ?? part.toolName}</span>
      }
      return part.type === 'text' ? <p key={index}>{part.text}</p> : null
    })}
  </div>
}

/** Ask questions about what The Zig pays for. Answers come only from the app's own data. */
export function Ask() {
  const { messages, sendMessage, status, stop, error, regenerate, setMessages } = useChat({ transport })
  const [input, setInput] = useState('')
  const end = useRef<HTMLDivElement>(null)
  const busy = status === 'submitted' || status === 'streaming'

  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [messages, status])

  function ask(text: string) {
    const question = text.trim()
    if (!question || busy) return
    void sendMessage({ text: question })
    setInput('')
  }
  const submit = (event: FormEvent) => { event.preventDefault(); ask(input) }

  return <section className="panel ask">
    <div className="ask-thread">
      {!messages.length && <div className="ask-empty">
        <p>Ask about subscriptions, licences, renewals, savings or spend.</p>
        <div className="ask-suggestions">{suggestions.map(text => <button key={text} type="button" onClick={() => ask(text)}>{text}</button>)}</div>
      </div>}
      {messages.map(message => <Message key={message.id} message={message} />)}
      {status === 'submitted' && <div className="ask-reply"><span className="ask-lookup"><LoaderCircle size={12} className="animate-spin" /> Thinking</span></div>}
      {error && <div className="notice error" role="alert">{error.message.startsWith('{') ? "Ask couldn't answer just now." : error.message}
        <button className="text-button" onClick={() => void regenerate()}><RotateCcw size={14} /> Try again</button></div>}
      <div ref={end} />
    </div>
    <form className="ask-input" onSubmit={submit}>
      <textarea value={input} rows={1} placeholder="Ask a question" aria-label="Question" maxLength={1000}
        onChange={event => setInput(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); ask(input) } }} />
      {messages.length > 0 && !busy && <Button type="button" variant="ghost" size="sm" onClick={() => setMessages([])}>New chat</Button>}
      {busy
        ? <Button type="button" size="icon" variant="outline" aria-label="Stop" onClick={() => void stop()}><Square /></Button>
        : <Button type="submit" size="icon" aria-label="Send" disabled={!input.trim()}><ArrowUp /></Button>}
    </form>
  </section>
}

import { useEffect, useRef, useState } from 'react'

// The browser's built-in speech recognition (Chrome, Edge, Safari). Free and nothing to deploy;
// it is hidden where the browser doesn't support it.
type Recognition = {
  continuous: boolean; interimResults: boolean; lang: string
  onresult: ((event: { resultIndex: number; results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void; stop(): void
}
type RecognitionClass = new () => Recognition
const RecognitionImpl = (window as unknown as { SpeechRecognition?: RecognitionClass; webkitSpeechRecognition?: RecognitionClass }).SpeechRecognition
  ?? (window as unknown as { webkitSpeechRecognition?: RecognitionClass }).webkitSpeechRecognition

const errors: Record<string, string> = {
  'not-allowed': 'Microphone access is blocked. Allow it in the browser to dictate.',
  'service-not-allowed': 'Microphone access is blocked. Allow it in the browser to dictate.',
  'no-speech': "Didn't hear anything. Try again.",
  'audio-capture': 'No microphone found.',
  network: "Dictation couldn't reach the speech service.",
}

/** Dictate into the question box: words appear as you speak, after whatever was already typed. */
export function useDictation(value: string, setValue: (value: string) => void) {
  const [listening, setListening] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const recognition = useRef<Recognition | null>(null)
  const base = useRef('')

  useEffect(() => () => recognition.current?.stop(), [])

  function start() {
    if (!RecognitionImpl) return
    const instance = new RecognitionImpl()
    instance.continuous = true
    instance.interimResults = true
    instance.lang = navigator.language || 'en-GB'
    base.current = value ? `${value.trimEnd()} ` : ''
    instance.onresult = event => {
      let heard = ''
      for (let i = 0; i < event.results.length; i++) heard += event.results[i][0].transcript
      setValue(base.current + heard.trimStart())
    }
    instance.onerror = event => { if (event.error !== 'aborted') setError(errors[event.error] ?? 'Dictation stopped.') }
    instance.onend = () => setListening(false)
    recognition.current = instance
    setError(null)
    instance.start()
    setListening(true)
  }
  function stop() {
    recognition.current?.stop()
    recognition.current = null
    setListening(false)
  }
  return { supported: !!RecognitionImpl, listening, error, stop, toggle: () => (listening ? stop() : start()) }
}

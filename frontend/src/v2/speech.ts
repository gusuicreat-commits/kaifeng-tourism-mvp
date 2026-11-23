import { onBeforeUnmount, ref } from 'vue'
import { ApiError } from './client'
import { encodeWav, MAX_RECORDING_SECONDS } from './wav'

export function useSpeechInput(
  transcribe: (audio: Blob) => Promise<{ text: string }>,
  fill: (text: string) => void,
) {
  const recording = ref(false),
    processing = ref(false),
    elapsed = ref(0),
    error = ref('')
  const unavailable = ref(
    typeof MediaRecorder === 'undefined' ||
      !navigator.mediaDevices?.getUserMedia ||
      !window.AudioContext
      ? '浏览器不支持录音，请输入文字'
      : '',
  )
  let recorder: MediaRecorder | null = null,
    stream: MediaStream | null = null
  let timer: ReturnType<typeof setTimeout> | undefined,
    ticker: ReturnType<typeof setInterval> | undefined
  let generation = 0
  function cleanup() {
    clearTimeout(timer)
    clearInterval(ticker)
    stream?.getTracks().forEach((track) => track.stop())
    stream = null
    recording.value = false
  }
  function stop() {
    if (recorder?.state === 'recording') recorder.stop()
    cleanup()
  }
  function cancel() {
    generation++
    stop()
    processing.value = false
  }
  async function start() {
    if (unavailable.value || processing.value || recording.value) return
    const current = ++generation
    processing.value = true
    error.value = ''
    let audioContext: AudioContext | null = null
    try {
      const media = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (current !== generation) {
        media.getTracks().forEach((track) => track.stop())
        return
      }
      stream = media
      recorder = new MediaRecorder(media)
      const chunks: Blob[] = []
      const audio = recorder
      audio.ondataavailable = (event) => {
        if (event.data.size) chunks.push(event.data)
      }
      audio.onerror = () => {
        cancel()
        error.value = '录音未能完成，请输入文字'
      }
      audio.onstop = async () => {
        cleanup()
        if (current !== generation) return
        processing.value = true
        try {
          audioContext = new AudioContext()
          const decoded = await audioContext.decodeAudioData(
            await new Blob(chunks, { type: audio.mimeType }).arrayBuffer(),
          )
          const channels = Array.from({ length: decoded.numberOfChannels }, (_, index) =>
            decoded.getChannelData(index),
          )
          if (current !== generation) return
          const result = await transcribe(
            new Blob([encodeWav(channels, decoded.sampleRate)], { type: 'audio/wav' }),
          )
          if (current === generation) fill(result.text)
        } catch (cause) {
          if (current === generation)
            error.value =
              cause instanceof ApiError && cause.code === 'speech_not_configured'
                ? cause.message
                : '语音识别未能完成，请输入文字'
        } finally {
          if (audioContext) await audioContext.close().catch(() => {})
          if (current === generation) processing.value = false
        }
      }
      audio.start()
      elapsed.value = 0
      recording.value = true
      processing.value = false
      const startedAt = Date.now()
      ticker = setInterval(() => {
        elapsed.value = Math.min(60, Math.floor((Date.now() - startedAt) / 1000))
      }, 250)
      timer = setTimeout(stop, MAX_RECORDING_SECONDS * 1000)
    } catch (cause) {
      cleanup()
      if (current !== generation) return
      if (
        cause instanceof DOMException &&
        ['NotAllowedError', 'SecurityError'].includes(cause.name)
      ) {
        unavailable.value = '麦克风权限未开启，请输入文字'
      } else error.value = '麦克风暂不可用，请输入文字'
      processing.value = false
    }
  }
  onBeforeUnmount(cancel)
  return { recording, processing, elapsed, error, unavailable, start, stop, cancel }
}

import { onBeforeUnmount, ref } from 'vue'
import { ApiError } from './client'
import { encodeWav, MAX_RECORDING_SECONDS } from './wav'

export function useSpeechInput(
  transcribe: (audio: Blob) => Promise<{ text: string }>,
  fill: (text: string) => void,
) {
  const recording = ref(false),
    requesting = ref(false),
    processing = ref(false),
    elapsed = ref(0),
    level = ref(0),
    error = ref('')
  const unavailable = ref(
    typeof window === 'undefined' ||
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
  // Live input loudness (0–1) so the record button can breathe with the voice; purely visual.
  let meter: AudioContext | null = null,
    frame = 0
  function startMeter(media: MediaStream) {
    try {
      meter = new AudioContext()
      if (meter.state === 'suspended') void meter.resume().catch(() => {})
      const analyser = meter.createAnalyser()
      analyser.fftSize = 512
      meter.createMediaStreamSource(media).connect(analyser)
      const samples = new Uint8Array(analyser.fftSize)
      const tick = () => {
        analyser.getByteTimeDomainData(samples)
        let sum = 0
        for (const sample of samples) sum += ((sample - 128) / 128) ** 2
        const rms = Math.sqrt(sum / samples.length)
        level.value = level.value * 0.6 + Math.min(1, rms * 4) * 0.4
        frame = requestAnimationFrame(tick)
      }
      tick()
    } catch {
      level.value = 0
    }
  }
  function stopMeter() {
    if (frame) cancelAnimationFrame(frame)
    frame = 0
    void meter?.close().catch(() => {})
    meter = null
    level.value = 0
  }
  function cleanup() {
    stopMeter()
    clearTimeout(timer)
    clearInterval(ticker)
    stream?.getTracks().forEach((track) => track.stop())
    stream = null
    recording.value = false
  }
  function stop() {
    if (recorder?.state !== 'recording') return
    // Lock before releasing the stream. MediaRecorder's stop event may run on a later task.
    processing.value = true
    try {
      recorder.stop()
      cleanup()
    } catch {
      cancel()
      error.value = '录音未能完成，请再试一次或输入文字'
    }
  }
  function cancel() {
    generation++
    const audio = recorder
    recorder = null
    try {
      if (audio?.state === 'recording') audio.stop()
    } catch {
      // Releasing the microphone is still required if the recorder has already stopped itself.
    }
    cleanup()
    requesting.value = false
    processing.value = false
    elapsed.value = 0
    error.value = ''
  }
  async function start() {
    if (unavailable.value || requesting.value || processing.value || recording.value) return
    const current = ++generation
    requesting.value = true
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
        if (current === generation && event.data.size) chunks.push(event.data)
      }
      audio.onerror = () => {
        if (current !== generation) return
        cancel()
        error.value = '录音未能完成，请再试一次或输入文字'
      }
      audio.onstop = async () => {
        if (current !== generation) return
        recorder = null
        processing.value = true
        cleanup()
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
          if (current === generation) {
            const text = result.text.trim()
            if (text) fill(text)
            else error.value = '没识别到文字，请再试一次或输入文字'
          }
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
      startMeter(media)
      elapsed.value = 0
      recording.value = true
      requesting.value = false
      const startedAt = Date.now()
      ticker = setInterval(() => {
        elapsed.value = Math.min(MAX_RECORDING_SECONDS, Math.floor((Date.now() - startedAt) / 1000))
      }, 250)
      timer = setTimeout(stop, MAX_RECORDING_SECONDS * 1000)
    } catch (cause) {
      if (current !== generation) return
      recorder = null
      cleanup()
      if (
        cause instanceof DOMException &&
        ['NotAllowedError', 'SecurityError'].includes(cause.name)
      ) {
        unavailable.value = '麦克风权限未开启，请输入文字'
      } else error.value = '麦克风暂不可用，请输入文字'
      requesting.value = false
    }
  }
  onBeforeUnmount(cancel)
  return { recording, requesting, processing, elapsed, level, error, unavailable, start, stop, cancel }
}

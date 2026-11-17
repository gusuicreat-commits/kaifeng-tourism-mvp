export const SPEECH_SAMPLE_RATE = 16000
export const MAX_RECORDING_SECONDS = 60

export function resampleMono(channels: readonly Float32Array[], sampleRate: number): Float32Array {
  if (
    !channels.length ||
    !Number.isFinite(sampleRate) ||
    sampleRate <= 0 ||
    channels.some((channel) => channel.length !== channels[0].length)
  ) {
    throw new Error('invalid_audio')
  }
  const length = Math.min(channels[0].length, Math.floor(sampleRate * MAX_RECORDING_SECONDS))
  const output = new Float32Array(Math.floor((length * SPEECH_SAMPLE_RATE) / sampleRate))
  const ratio = sampleRate / SPEECH_SAMPLE_RATE
  for (let i = 0; i < output.length; i++) {
    const position = i * ratio
    const left = Math.min(Math.floor(position), length - 1)
    const right = Math.min(left + 1, length - 1)
    const fraction = position - left
    let value = 0
    for (const channel of channels) {
      const first = Number.isFinite(channel[left]) ? channel[left] : 0
      const second = Number.isFinite(channel[right]) ? channel[right] : 0
      value += first * (1 - fraction) + second * fraction
    }
    output[i] = value / channels.length
  }
  return output
}

export function encodeWav(channels: readonly Float32Array[], sampleRate: number): ArrayBuffer {
  const samples = resampleMono(channels, sampleRate)
  const output = new ArrayBuffer(44 + samples.length * 2)
  const view = new DataView(output)
  const text = (offset: number, value: string) => {
    for (let i = 0; i < value.length; i++) view.setUint8(offset + i, value.charCodeAt(i))
  }
  text(0, 'RIFF')
  view.setUint32(4, output.byteLength - 8, true)
  text(8, 'WAVE')
  text(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, SPEECH_SAMPLE_RATE, true)
  view.setUint32(28, SPEECH_SAMPLE_RATE * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  text(36, 'data')
  view.setUint32(40, samples.length * 2, true)
  samples.forEach((sample, index) => {
    const value = Number.isFinite(sample) ? Math.max(-1, Math.min(1, sample)) : 0
    view.setInt16(44 + index * 2, Math.round(value * (value < 0 ? 32768 : 32767)), true)
  })
  return output
}

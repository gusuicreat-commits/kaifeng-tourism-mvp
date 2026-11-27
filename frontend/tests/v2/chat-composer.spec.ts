import { expect, test, type Page, type Route } from '@playwright/test'

async function mockSpeech(page: Page, deferred: boolean) {
  await page.addInitScript((manual) => {
    const permission: ((stream: object) => void)[] = []
    const endings: (() => void)[] = []
    const released: number[] = []
    let requests = 0
    const stream = (id: number) => ({ id, getTracks: () => [{ stop: () => released.push(id) }] })
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {
      getUserMedia: () => {
        const id = requests++
        return manual ? new Promise((resolve) => { permission[id] = resolve }) : Promise.resolve(stream(id))
      },
    } })
    class Recorder {
      state = 'inactive'
      mimeType = 'audio/webm'
      onstop?: () => void
      ondataavailable?: (event: { data: Blob }) => void
      constructor(private readonly media: { id: number }) {}
      start() { this.state = 'recording' }
      stop() {
        this.state = 'inactive'
        const finish = () => {
          this.ondataavailable?.({ data: new Blob(['speech']) })
          this.onstop?.()
        }
        if (manual) endings[this.media.id] = finish
        else queueMicrotask(finish)
      }
    }
    class Audio {
      state = 'running'
      createAnalyser() {
        return { fftSize: 512, getByteTimeDomainData: (samples: Uint8Array) => samples.fill(164) }
      }
      createMediaStreamSource() { return { connect() {} } }
      async decodeAudioData() {
        return { sampleRate: 16000, numberOfChannels: 1, getChannelData: () => new Float32Array(16000) }
      }
      async close() {}
    }
    Object.defineProperty(window, 'MediaRecorder', { value: Recorder })
    Object.defineProperty(window, 'AudioContext', { value: Audio })
    Object.assign(window, { mockSpeechControls: {
      ready: (id: number) => !!permission[id],
      grant: (id: number) => permission[id](stream(id)),
      finish: (id: number) => endings[id](),
      released,
    } })
  }, deferred)
}

async function mockTrip(page: Page) {
  const messages: Record<string, unknown>[] = []
  const trip = { trip_id: 'chat-test', lifecycle: 'draft',
    basket: { play: { must: [], want: [], backup: [] }, eat: { must: [], want: [], backup: [] } },
  }
  await page.route('**/api/v2/**', (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/trips') || path.endsWith('/trips/chat-test')) return route.fulfill({ json: trip })
    if (path.endsWith('/requirements')) return route.fulfill({ json: { fields: {}, open_questions: [] } })
    if (path.endsWith('/auth/me') || path.endsWith('/me/trips/current')) return route.fulfill({ json: null })
    if (path.endsWith('/assistant/messages')) {
      messages.push(route.request().postDataJSON())
      return route.fulfill({ json: { conversation_id: 'chat', message_id: 'reply', display_text: '收到',
        visible_answer: '收到', outcome_lines: [], proposals: [], questions: [], confirmation_buttons: [],
        job: null, candidate: null, resume: {}, stop_reason: 'final' } })
    }
    return route.fulfill({ json: {} })
  })
  return messages
}

test('voice adds to a typed draft and only sends after the visitor edits and confirms', async ({ page }) => {
  if (page.viewportSize()!.width <= 768) await page.setViewportSize({ width: 320, height: 700 })
  await mockSpeech(page, false)
  const messages = await mockTrip(page)
  await page.route('**/api/v2/speech/transcriptions', (route) => route.fulfill({ json: { text: '想坐公交' } }))
  await page.goto('/assistant')
  const input = page.getByLabel('给小汴梁的消息')
  if (page.viewportSize()!.width === 320) await expect(input).not.toBeFocused()
  await expect(page.getByRole('button', { name: '发送', exact: true })).toHaveCount(0)
  await input.fill('先去清明上河园')
  await input.press('End')
  await input.press('Enter')
  await expect(input).toHaveValue('先去清明上河园\n')
  await page.getByRole('button', { name: '开始录音' }).click()
  await expect(page.getByText('录音中', { exact: false })).toBeVisible()
  await expect(page.locator('.chat-character')).toHaveAttribute('data-pose', 'listening')
  await expect.poll(() => page.locator('.composer-wave i').nth(4).getAttribute('style')).not.toContain('scaleY(0.2)')
  expect(messages).toHaveLength(0)
  await page.getByRole('button', { name: '停止录音' }).click()
  await expect(input).toHaveValue('先去清明上河园\n想坐公交')
  await expect(page.getByText('转写已加入，可修改后再发送。')).toBeVisible()
  if (page.viewportSize()!.width === 320) {
    await expect(input).not.toBeFocused()
    expect(await page.locator('.composer-pill').evaluate((pill) => {
      const { left, right } = pill.getBoundingClientRect()
      return left >= 0 && right <= innerWidth && pill.scrollWidth <= pill.clientWidth
    })).toBe(true)
  }
  expect(messages).toHaveLength(0)
  await input.fill('先去清明上河园\n改坐出租车')
  await input.press('Control+Enter')
  await expect.poll(() => messages).toMatchObject([{ text: '先去清明上河园\n改坐出租车',
    channel: 'voice', page_context: { route: '/assistant' } }])
})

test('cancellation ignores stale permissions, recorder events and transcription without disturbing a new recording', async ({ page }) => {
  await mockSpeech(page, true)
  const messages = await mockTrip(page)
  let pending: Route | undefined
  let uploads = 0
  await page.route('**/api/v2/speech/transcriptions', (route) => { uploads++; pending = route })
  await page.goto('/assistant')
  const input = page.getByLabel('给小汴梁的消息')
  const mic = page.getByRole('button', { name: '开始录音' })
  const cancel = page.getByRole('button', { name: '取消录音' })
  const stop = page.getByRole('button', { name: '停止录音' })
  const grant = async (id: number) => {
    await expect.poll(() => page.evaluate((id) => (window as any).mockSpeechControls.ready(id), id)).toBe(true)
    await page.evaluate((id) => (window as any).mockSpeechControls.grant(id), id)
  }
  await input.fill('还没发出的文字')
  await mic.click()
  await expect(page.getByText('等待麦克风授权…')).toBeVisible()
  await expect(input).toBeDisabled()
  await cancel.click()
  await mic.click()
  await grant(1)
  await expect(stop).toBeEnabled()
  await grant(0)
  await expect.poll(() => page.evaluate(() => (window as any).mockSpeechControls.released)).toEqual([0])
  await expect(stop).toBeEnabled()
  await stop.click()
  await expect(page.getByText('正在把语音转成文字…')).toBeVisible()
  await expect(page.locator('.chat-character')).toHaveAttribute('data-pose', 'thinking')
  await expect(mic).toHaveCount(0)
  await cancel.click()
  await mic.click()
  await grant(2)
  await page.evaluate(() => (window as any).mockSpeechControls.finish(1))
  await expect(stop).toBeEnabled()
  expect(uploads).toBe(0)
  await stop.click()
  await page.evaluate(() => (window as any).mockSpeechControls.finish(2))
  await expect.poll(() => uploads).toBe(1)
  await cancel.click()
  await expect(input).toHaveValue('还没发出的文字')
  const response = page.waitForResponse((response) => response.url().endsWith('/speech/transcriptions'))
  await pending!.fulfill({ json: { text: '这段内容已取消' } })
  await (await response).finished()
  await expect(input).toHaveValue('还没发出的文字')
  expect(messages).toHaveLength(0)
})

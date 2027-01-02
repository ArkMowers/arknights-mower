import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { compile, createRenderer, effectScope, nextTick, proxyRefs, reactive } from 'vue'
import ChatBot from './ChatBot.vue'

const state = vi.hoisted(() => ({
  feedback: null,
  cleanup: null,
  notice: null,
  push: null,
  mower: null,
  axios: null,
  dialog: null
}))
vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() }),
  inject: (key) => (key === 'axios' ? state.axios : state.feedback),
  onBeforeUnmount: (callback) => (state.cleanup = callback)
}))
vi.mock('naive-ui', () => ({ useMessage: () => state.notice, useDialog: () => state.dialog }))
vi.mock('@/stores/mower', () => ({ useMowerStore: () => state.mower }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: state.push }) }))

class FakeSocket {
  static OPEN = 1
  static instances = []
  readyState = 0
  send = vi.fn()
  close = vi.fn(() => {
    this.readyState = 3
  })
  constructor(url) {
    this.url = url
    FakeSocket.instances.push(this)
  }
  open() {
    this.readyState = 1
    this.onopen()
  }
  receive(data) {
    this.onmessage({ data: JSON.stringify(data) })
  }
}

let scope
let component
let emit
let props
async function flush() {
  await nextTick()
  await nextTick()
}

beforeEach(async () => {
  state.feedback = vi.fn()
  state.notice = { success: vi.fn(), error: vi.fn(), warning: vi.fn() }
  state.dialog = { warning: vi.fn() }
  state.mower = reactive({ ai_assistant_enabled: true })
  state.axios = {
    defaults: { headers: { common: { 'X-Mower-Config-Generation': 'page-generation' } } },
    get: vi.fn().mockResolvedValue({ data: { conversations: [] } }),
    delete: vi.fn().mockResolvedValue({ data: { ok: true } }),
    post: vi.fn().mockResolvedValue({ data: { ok: true } })
  }
  state.push = vi.fn()
  FakeSocket.instances = []
  vi.useFakeTimers()
  vi.stubGlobal('window', {
    location: { search: '?token=test-session' },
    innerWidth: 1280,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn()
  })
  vi.stubGlobal('WebSocket', FakeSocket)
  vi.stubGlobal('navigator', { clipboard: { writeText: vi.fn().mockResolvedValue() } })
  scope = effectScope()
  emit = vi.fn()
  props = reactive({ show: true })
  component = scope.run(() => ChatBot.setup(props, { expose: vi.fn(), emit }))
  await flush()
})
afterEach(() => {
  state.cleanup?.()
  scope.stop()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})
function send(text = '检查日志') {
  component.userInput.value = text
  component.sendMessage()
  return FakeSocket.instances.at(-1)
}

function restoreTurn(turn) {
  component.restoreConversation({ id: 'conversation', turns: [turn] })
}

describe('AI chat interactions', () => {
  it('waits for relay history before sending the first authenticated chat turn', async () => {
    vi.stubEnv('DEV', false)
    const origin = 'https://trial.free.mower.work:58000'
    window.location = new URL(origin)
    window.sessionStorage = { getItem: () => 'relay-instance-token' }
    vi.stubGlobal('location', window.location)
    vi.stubGlobal('document', { querySelector: () => ({ content: 'a'.repeat(64) }) })
    component.historyReady.value = false
    let finish
    state.axios.get.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))
    const loading = component.loadHistory({ restore: true })
    expect(state.axios.get).toHaveBeenLastCalledWith('/ai/conversations')
    expect(send('第一条消息')).toBeUndefined()
    finish({ data: { conversations: [] } })
    await loading
    const socket = send('第一条消息')
    expect(socket.url).toBe(
      'wss://trial.free.mower.work:58000/ws/chat?relay_build=' + 'a'.repeat(64)
    )
    socket.open()
    const frames = socket.send.mock.calls.map(([data]) => JSON.parse(data))
    expect(frames[0]).toEqual({ token: 'relay-instance-token' })
    expect(frames[1]).toMatchObject({
      message: '第一条消息',
      conversation_id: null,
      generation: 'page-generation'
    })
  })

  it.each([
    ['http://mower.example:18000', 'ws://mower.example:18000/ws/chat'],
    ['https://mower.example', 'wss://mower.example/ws/chat'],
    ['https://mower.example:8443', 'wss://mower.example:8443/ws/chat'],
    ['https://[2001:db8::1]:8443', 'wss://[2001:db8::1]:8443/ws/chat']
  ])('uses the public origin %s and sends credentials before the message', (origin, url) => {
    vi.stubEnv('DEV', false)
    vi.stubGlobal('location', { origin })
    window.location.search = '?token=test%2Bsecret%26value'
    const socket = send('hello')
    expect(socket.url).toBe(url)
    socket.open()
    expect(JSON.parse(socket.send.mock.calls[0][0])).toEqual({ token: 'test+secret&value' })
    expect(JSON.parse(socket.send.mock.calls[1][0])).toEqual({
      message: 'hello',
      conversation_id: null,
      request_id: expect.any(String),
      generation: 'page-generation'
    })
  })

  it.each(['/', '/mowersettings', '/mowersettings#mower-data'])(
    'closes the assistant before settings navigation from %s and keeps its conversation',
    async (path) => {
      const { createMemoryHistory, createRouter } = await vi.importActual('vue-router')
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/', component: {} },
          { path: '/mowersettings', component: {} },
          { path: '/settings/accounts', component: {} }
        ]
      })
      await router.push(path)
      await router.isReady()
      const visibleDuringNavigation = []
      router.beforeEach(() => {
        visibleDuringNavigation.push(props.show)
      })
      state.push.mockImplementation((target) => router.push(target))
      emit.mockImplementation((event, visible) => {
        if (event === 'update:show') props.show = visible
      })
      const socket = send()
      socket.open()
      socket.receive({ reply: '保留正在回复的内容' })
      component.userInput.value = '保留未发送的草稿'

      component.openSettings()
      await state.push.mock.results.at(-1).value
      await flush()

      expect(props.show).toBe(false)
      expect(component.show.value).toBe(false)
      expect(visibleDuringNavigation.every((visible) => visible === false)).toBe(true)
      // AI 模型服务在账号与服务中，打开后直接定位到这一组。
      expect(router.currentRoute.value.path).toBe('/settings/accounts')
      expect(router.currentRoute.value.hash).toBe('#ai')
      expect(component.userInput.value).toBe('保留未发送的草稿')
      expect(component.chatHistory.value.at(-1).content).toBe('保留正在回复的内容')
      expect(socket.close).not.toHaveBeenCalled()
      props.show = true
      await flush()
      expect(component.show.value).toBe(true)
    }
  )

  it('shows the refusal on lazy mount when authorization is already disabled', async () => {
    await flush()
    state.cleanup?.()
    scope.stop()
    state.mower.ai_assistant_enabled = false
    scope = effectScope()
    component = scope.run(() => ChatBot.setup({ show: true }, { expose: vi.fn(), emit }))
    expect(state.dialog.warning).toHaveBeenCalledOnce()
    expect(emit).toHaveBeenCalledWith('update:show', false)
    expect(FakeSocket.instances).toHaveLength(0)
  })

  it('keeps the entry usable but refuses disabled chat before opening a socket', async () => {
    state.mower.ai_assistant_enabled = false
    await flush()
    expect(state.dialog.warning).toHaveBeenCalledWith({
      title: '管理员未开启',
      content: '当前实例暂未开启该功能，请联系管理员。',
      positiveText: '知道了'
    })
    expect(emit).toHaveBeenCalledWith('update:show', false)
    component.userInput.value = '保留草稿'
    component.sendMessage()
    expect(FakeSocket.instances).toHaveLength(0)
    expect(component.chatHistory.value).toEqual([])
    expect(component.userInput.value).toBe('保留草稿')
  })

  it('does not establish chat while the server authorization snapshot is unknown', () => {
    state.mower.ai_assistant_enabled = null
    send()
    expect(FakeSocket.instances).toHaveLength(0)
    expect(component.chatHistory.value).toEqual([])
    expect(state.notice.warning).toHaveBeenCalledOnce()
    expect(state.dialog.warning).not.toHaveBeenCalled()
  })

  it('shows the administrator notice if a restarted backend refuses an existing authorization snapshot', () => {
    const socket = send()
    socket.open()
    socket.receive({
      code: 'ai_assistant_disabled',
      error: '当前实例暂未开启该功能，请联系管理员。'
    })
    expect(socket.close).toHaveBeenCalledOnce()
    expect(component.loading.value).toBe(false)
    expect(state.dialog.warning).toHaveBeenCalledOnce()
    expect(emit).toHaveBeenCalledWith('update:show', false)
  })

  it.each([
    ['connecting', true],
    ['streaming', true],
    ['connecting', false],
    ['streaming', false]
  ])(
    'ends a %s reply when authorization is disabled with panel visible=%s',
    async (phase, visible) => {
      const first = send()
      if (phase === 'streaming') {
        first.open()
        first.receive({ reply: '已收到的部分回复' })
      }
      const partial = component.chatHistory.value.at(-1)
      props.show = visible
      await flush()
      expect(component.loading.value).toBe(true)
      state.mower.ai_assistant_enabled = false
      await flush()
      expect(component.loading.value).toBe(false)
      expect(component.connecting.value).toBe(false)
      expect(vi.getTimerCount()).toBe(0)
      expect(first.close).toHaveBeenCalledOnce()
      expect(first.onclose).toBeNull()
      expect(first.onmessage).toBeNull()
      expect(partial.error).toBe(true)
      expect(partial.content).toContain('管理员未开启')
      if (phase === 'streaming') expect(partial.content).toContain('已收到的部分回复')
      expect(state.dialog.warning).toHaveBeenCalledTimes(visible ? 1 : 0)
      const retained = partial.content
      state.mower.ai_assistant_enabled = true
      props.show = true
      await flush()
      const second = send('恢复后重新查询')
      expect(second).not.toBe(first)
      expect(FakeSocket.instances).toHaveLength(2)
      second.open()
      second.receive({ reply: '新的回复' })
      second.receive({ done: true })
      expect(component.chatHistory.value.at(-1).content).toBe('新的回复')
      expect(partial.content).toBe(retained)
      component.newConversation()
      expect(component.chatHistory.value).toEqual([])
    }
  )

  it('drags by the header with pointer capture and stops after cancellation', () => {
    component.selectLayout('floating')
    component.panelRef.value = { getBoundingClientRect: () => ({ left: 800, top: 300 }) }
    const handle = {
      setPointerCapture: vi.fn(),
      hasPointerCapture: vi.fn(() => true),
      releasePointerCapture: vi.fn()
    }
    const event = {
      button: 0,
      pointerId: 4,
      clientX: 830,
      clientY: 320,
      target: { closest: () => null },
      currentTarget: handle,
      preventDefault: vi.fn()
    }
    component.startDrag(event)
    expect(handle.setPointerCapture).toHaveBeenCalledWith(4)
    component.startDrag({ ...event, pointerId: 5 })
    expect(handle.setPointerCapture).toHaveBeenCalledTimes(1)
    component.moveDrag({ pointerId: 5, clientX: 300, clientY: 200 })
    expect(component.panelPosition.value).toBeNull()
    component.moveDrag({ pointerId: 4, clientX: 330, clientY: 220 })
    expect(component.panelStyle.value).toMatchObject({
      '--chat-left': '300px',
      '--chat-top': '200px'
    })
    component.endDrag(event)
    expect(handle.releasePointerCapture).toHaveBeenCalledWith(4)
    expect(component.dragging.value).toBe(false)
    component.moveDrag({ pointerId: 4, clientX: 430, clientY: 320 })
    expect(component.panelPosition.value).toEqual({ x: 300, y: 200 })
    expect(component.chatHistory.value).toEqual([])
    expect(FakeSocket.instances).toHaveLength(0)
  })

  it('leaves header controls and the mobile panel free of dragging', () => {
    component.selectLayout('floating')
    component.panelRef.value = { getBoundingClientRect: () => ({ left: 800, top: 300 }) }
    const event = {
      button: 0,
      pointerId: 1,
      target: { closest: () => ({}) },
      currentTarget: { setPointerCapture: vi.fn() },
      preventDefault: vi.fn()
    }
    component.startDrag(event)
    event.target.closest = () => null
    component.startDrag({ ...event, button: 2 })
    window.innerWidth = 390
    component.startDrag(event)
    expect(event.currentTarget.setPointerCapture).not.toHaveBeenCalled()
    expect(event.preventDefault).not.toHaveBeenCalled()
    expect(component.dragging.value).toBe(false)
  })

  it('fills suggestions without sending and waits for the whole streamed reply', () => {
    expect(component.chatHistory.value).toEqual([])
    component.useSuggestion(component.suggestions[0])
    expect(FakeSocket.instances).toHaveLength(0)
    expect(component.userInput.value).toBe(component.suggestions[0].description)
    const socket = send('  检查日志  ')
    socket.open()
    expect(socket.send.mock.calls.map(([data]) => JSON.parse(data))).toEqual([
      { token: 'test-session' },
      {
        message: '检查日志',
        conversation_id: null,
        request_id: expect.any(String),
        generation: 'page-generation'
      }
    ])
    socket.receive({ reply: '正在查询\n' })
    expect(component.loading.value).toBe(true)
    component.userInput.value = '下一条草稿'
    component.sendMessage()
    expect(socket.send).toHaveBeenCalledTimes(2)
    expect(component.userInput.value).toBe('下一条草稿')
    socket.receive({ reply: '查询完成' })
    socket.receive({ done: true })
    expect(component.loading.value).toBe(false)
    expect(component.chatHistory.value.at(-1).content).toBe('正在查询\n查询完成')
    component.sendMessage()
    expect(component.chatHistory.value).toHaveLength(4)
    expect(JSON.parse(socket.send.mock.calls.at(-1)[0])).toEqual({
      message: '下一条草稿',
      conversation_id: null,
      request_id: expect.any(String),
      generation: 'page-generation'
    })
  })

  it('does not send Chinese composition or Shift+Enter as a message', () => {
    component.userInput.value = '正在输入'
    const preventDefault = vi.fn()
    for (const event of [{ isComposing: true }, { keyCode: 229 }, { shiftKey: true }]) {
      component.onInputKeydown({ key: 'Enter', preventDefault, ...event })
    }
    expect(preventDefault).not.toHaveBeenCalled()
    expect(component.chatHistory.value).toEqual([])
    component.onInputKeydown({ key: 'Enter', preventDefault })
    expect(preventDefault).toHaveBeenCalledOnce()
    expect(component.chatHistory.value).toHaveLength(2)
  })

  it('reports missing credentials and connection timeouts without leaving a busy turn', () => {
    window.location.search = ''
    send()
    expect(FakeSocket.instances).toHaveLength(0)
    expect(component.loading.value).toBe(false)
    expect(component.chatHistory.value.at(-1).error).toBe(true)
    window.location.search = '?token=test-session'
    const socket = send()
    vi.advanceTimersByTime(20000)
    expect(socket.close).toHaveBeenCalledOnce()
    expect(component.chatHistory.value.at(-1).content).toContain('超时')
    expect(component.loading.value).toBe(false)
  })

  it('reconnects to the same request and replaces the partial snapshot without resending', () => {
    const first = send()
    first.open()
    const request = JSON.parse(first.send.mock.calls[1][0])
    first.receive({ conversation_id: 'saved', turn_id: 7 })
    first.receive({ reply: '已查询的内容' })
    first.onclose()
    const partial = component.chatHistory.value.at(-1)
    expect(partial.content).toBe('已查询的内容')
    expect(partial.error).toBe(false)
    expect(component.loading.value).toBe(true)
    expect(component.connectionLost.value).toBe(true)
    vi.advanceTimersByTime(1000)
    const second = FakeSocket.instances.at(-1)
    second.open()
    expect(JSON.parse(second.send.mock.calls[1][0])).toEqual({
      resume: true,
      conversation_id: 'saved',
      request_id: request.request_id,
      turn_id: 7,
      generation: 'page-generation'
    })
    second.receive({
      snapshot: {
        conversation_id: 'saved',
        turn_id: 7,
        assistant: '已查询的内容和后续结果',
        status: 'complete',
        events: []
      }
    })
    expect(component.chatHistory.value).toHaveLength(2)
    expect(partial.content).toBe('已查询的内容和后续结果')
    expect(component.loading.value).toBe(false)
    expect(component.connectionLost.value).toBe(false)
  })

  it('uses the request identity when the initial acknowledgement is lost', () => {
    const first = send()
    first.open()
    const request = JSON.parse(first.send.mock.calls[1][0])
    first.onclose()
    vi.advanceTimersByTime(1000)
    const second = FakeSocket.instances.at(-1)
    second.open()
    expect(JSON.parse(second.send.mock.calls[1][0])).toEqual({
      resume: true,
      conversation_id: null,
      request_id: request.request_id,
      generation: 'page-generation'
    })
    second.receive({
      snapshot: {
        conversation_id: 'accepted',
        turn_id: 8,
        assistant: '已保存的回答',
        status: 'complete'
      }
    })
    expect(component.conversationId.value).toBe('accepted')
    expect(component.chatHistory.value).toHaveLength(2)
  })

  it('retains interrupted results and trims history after a terminal snapshot', () => {
    const socket = send()
    socket.open()
    component.chatHistory.value.unshift(
      ...Array.from({ length: 200 }, (_, i) => ({
        role: i % 2 ? 'bot' : 'user',
        content: '历史'
      }))
    )
    socket.receive({
      snapshot: {
        conversation_id: 'saved',
        turn_id: 7,
        assistant: '已开始的操作结果',
        status: 'cancelled',
        error: '已停止后续调用'
      }
    })
    expect(component.chatHistory.value).toHaveLength(200)
    expect(component.chatHistory.value.at(-1).content).toContain('已开始的操作结果')
    expect(component.chatHistory.value.at(-1).error).toBe(false)
    expect(component.chatHistory.value.at(-1).status).toBe('cancelled')
    expect(component.loading.value).toBe(false)
  })

  it('bounds automatic reconnection and cancels its timers on disposal', () => {
    const first = send()
    first.open()
    first.onerror()
    for (const delay of [1000, 2000, 4000]) {
      vi.advanceTimersByTime(delay)
      FakeSocket.instances.at(-1).onerror()
    }
    vi.advanceTimersByTime(60000)
    expect(FakeSocket.instances).toHaveLength(4)
    expect(component.loading.value).toBe(true)
    component.reconnectRun()
    expect(FakeSocket.instances).toHaveLength(5)
    state.cleanup()
    vi.advanceTimersByTime(60000)
    expect(FakeSocket.instances).toHaveLength(5)
  })

  it.each([{ error: '模型不可用' }, null, [], { done: true }])(
    'ends failed/empty replies for %j',
    (frame) => {
      const socket = send()
      socket.open()
      socket.receive(frame)
      expect(component.loading.value).toBe(false)
      expect(component.chatHistory.value.at(-1).error).toBe(true)
    }
  )

  it('keeps the draft and active request when hidden, and clears the session only when idle', () => {
    const socket = send()
    socket.open()
    component.userInput.value = '草稿'
    component.show.value = false
    expect(emit).toHaveBeenCalledWith('update:show', false)
    expect(socket.close).not.toHaveBeenCalled()
    component.newConversation()
    expect(component.chatHistory.value).toHaveLength(2)
    socket.receive({ reply: '已完成' })
    socket.receive({ done: true })
    component.newConversation()
    expect(socket.close).toHaveBeenCalledOnce()
    expect(socket.onmessage).toBeNull()
    expect(component.chatHistory.value).toEqual([])
    expect(component.userInput.value).toBe('')
  })

  it('does not pull the reader down while they inspect earlier messages', async () => {
    const socket = send()
    socket.open()
    const history = { scrollTop: 1000, scrollHeight: 1500, clientHeight: 500 }
    component.historyRef.value = history
    await flush()
    history.scrollTop = 0
    component.trackScroll()
    expect(component.atBottom.value).toBe(false)
    socket.receive({ reply: '新回复' })
    await flush()
    expect(history.scrollTop).toBe(0)
    component.scrollToLatest()
    expect(history.scrollTop).toBe(1500)
  })

  it('copies visible Markdown without conversation metadata and leaves HTML escaped', async () => {
    const content =
      '<script>alert(1)</script>\n**结果**<!--MOWER_MISS_STATE:{"flow":"missed_order"}-->'
    expect(component.renderMessage(content)).not.toContain('<script>')
    expect(component.renderMessage(content)).not.toContain('MOWER_MISS_STATE')
    await component.copyMessage({ content })
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      '<script>alert(1)</script>\n**结果**'
    )
    navigator.clipboard.writeText.mockRejectedValueOnce(new Error('denied'))
    await component.copyMessage({ content: '回复' })
    expect(state.notice.error).toHaveBeenCalledOnce()
  })

  it('can reopen feedback after dismissal without submitting or changing the reply', () => {
    expect(component.feedbackAvailable).toBe(true)
    const socket = send()
    socket.open()
    socket.receive({ reply: '排查建议', done: true })
    const reply = { ...component.chatHistory.value.at(-1) }
    for (let attempt = 0; attempt < 2; attempt++) {
      component.openFeedback()
      expect(state.feedback).toHaveBeenCalledTimes(attempt + 1)
      expect(emit).toHaveBeenCalledWith('update:show', false)
      props.show = true
    }
    expect(component.chatHistory.value.at(-1)).toEqual(reply)
    expect(state.axios.post).not.toHaveBeenCalled()
  })

  it('closes the socket and connection timer on component disposal', () => {
    const socket = send()
    state.cleanup()
    expect(socket.onclose).toBeNull()
    expect(socket.close).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('persistent conversations', () => {
  const saved = {
    id: 'saved-conversation',
    busy: false,
    turns: [
      { user: '之前的问题', assistant: '完整回复<!--MOWER_MISS_STATE:{}-->', status: 'complete' }
    ]
  }
  function historyResponses() {
    state.axios.get.mockImplementation(async (url) => ({
      data: url.endsWith('/saved-conversation')
        ? saved
        : { conversations: [{ id: saved.id, title: '之前的问题', updated: 1 }] }
    }))
  }
  it('restores the latest conversation on remount without creating a socket', async () => {
    state.cleanup()
    scope.stop()
    historyResponses()
    scope = effectScope()
    component = scope.run(() => ChatBot.setup(props, { expose: vi.fn(), emit }))
    await flush()
    expect(component.conversationId.value).toBe(saved.id)
    expect(component.chatHistory.value[1].content).toBe(saved.turns[0].assistant)
    expect(component.renderMessage(component.chatHistory.value[1].content)).not.toContain(
      'MOWER_MISS_STATE'
    )
    expect(FakeSocket.instances).toHaveLength(0)
    const socket = send('继续')
    socket.open()
    expect(JSON.parse(socket.send.mock.calls[1][0]).conversation_id).toBe(saved.id)
  })
  it('uses the acknowledged conversation after reconnect and preserves it when starting a new one', () => {
    const socket = send()
    socket.open()
    socket.receive({ conversation_id: 'persisted' })
    socket.receive({ reply: 'answer', done: true })
    socket.onclose()
    const next = send('继续')
    next.open()
    expect(JSON.parse(next.send.mock.calls[1][0]).conversation_id).toBe('persisted')
    next.receive({ reply: 'next', done: true })
    component.newConversation()
    expect(component.conversationId.value).toBeNull()
    expect(component.chatHistory.value).toEqual([])
    expect(state.axios.delete).not.toHaveBeenCalled()
  })
  it('deletes selected history and clears only through the history endpoint', async () => {
    historyResponses()
    await component.selectConversation(saved.id)
    await component.deleteConversation(saved.id)
    expect(state.axios.delete).toHaveBeenCalledWith(
      expect.stringContaining('/ai/conversations/saved-conversation')
    )
    expect(component.conversationId.value).toBeNull()
    await component.deleteConversation()
    expect(state.axios.delete).toHaveBeenLastCalledWith(
      expect.stringMatching(/\/ai\/conversations$/)
    )
    expect(component.conversations.value).toEqual([])
  })
  it('retains history on deletion failure and refuses to mutate during a reply', async () => {
    historyResponses()
    await component.selectConversation(saved.id)
    state.axios.delete.mockRejectedValue({ response: { data: { error: '会话正在回复' } } })
    await component.deleteConversation(saved.id)
    expect(component.historyError.value).toBe('会话正在回复')
    expect(component.conversationId.value).toBe(saved.id)
    state.axios.delete.mockClear()
    send()
    await component.deleteConversation(saved.id)
    expect(state.axios.delete).not.toHaveBeenCalled()
    expect(component.conversationId.value).toBe(saved.id)
  })
  it('blocks sending after an initial read failure until retry succeeds', async () => {
    component.historyReady.value = false
    state.axios.get.mockRejectedValue(new Error('offline'))
    await component.loadHistory({ restore: true })
    component.userInput.value = 'hello'
    expect(component.canSend.value).toBe(false)
    expect(component.historyError.value).toBeTruthy()
    state.axios.get.mockResolvedValue({ data: { conversations: [] } })
    await component.loadHistory({ restore: true })
    expect(component.canSend.value).toBe(true)
  })
  it('ignores an old generation or disposed history response', async () => {
    let resolve
    state.axios.get.mockReturnValue(
      new Promise((done) => {
        resolve = done
      })
    )
    const pending = component.loadHistory({ restore: true })
    state.axios.defaults.headers.common['X-Mower-Config-Generation'] = 'new-generation'
    resolve({ data: { conversations: [{ id: 'old', title: 'old' }] } })
    await pending
    expect(component.conversations.value).toEqual([])
    expect(component.chatHistory.value).toEqual([])
    state.axios.get.mockReturnValue(
      new Promise((done) => {
        resolve = done
      })
    )
    const disposed = component.loadHistory({ restore: true })
    state.cleanup()
    resolve({ data: { conversations: [{ id: 'old', title: 'old' }] } })
    await disposed
    expect(component.conversations.value).toEqual([])
  })
  it('attaches to an active history turn and restores confirmation after a reload', async () => {
    state.axios.get.mockResolvedValueOnce({ data: { conversations: [] } }).mockResolvedValueOnce({
      data: {
        ...saved,
        busy: true,
        turns: [{ id: 7, user: '执行', assistant: '部分', status: 'interrupted' }]
      }
    })
    await component.selectConversation(saved.id)
    const reply = component.chatHistory.value[1]
    expect(reply.error).toBe(false)
    expect(reply.content).toBe('部分')
    expect(component.loading.value).toBe(true)
    const socket = FakeSocket.instances.at(-1)
    socket.open()
    expect(JSON.parse(socket.send.mock.calls[1][0])).toEqual({
      resume: true,
      conversation_id: saved.id,
      turn_id: 7,
      generation: 'page-generation'
    })
    const event = {
      id: 'T7-1',
      type: 'approval',
      status: 'awaiting_approval',
      approval_id: 'original-nonce',
      digest: 'original-digest',
      expires_at: 1800000000
    }
    await component.sendControl('approve', event)
    expect(state.axios.post).not.toHaveBeenCalled()
    socket.receive({
      snapshot: {
        conversation_id: saved.id,
        turn_id: 7,
        assistant: '',
        draft: '',
        events: [event],
        status: 'running'
      }
    })
    expect(component.eventStatus(reply.events[0], reply)).toBe('待确认')
    expect(reply.events[0].expires_at).toBe(1800000000)
    await component.sendControl('approve', reply.events[0])
    await component.sendControl('approve', reply.events[0])
    expect(state.axios.post).toHaveBeenCalledExactlyOnceWith(
      `/ai/conversations/${saved.id}/turns/7/control`,
      { action: 'approve', approval_id: 'original-nonce', digest: 'original-digest' }
    )
    socket.receive({
      snapshot: {
        conversation_id: saved.id,
        turn_id: 7,
        assistant: '已完成',
        events: [],
        status: 'complete'
      }
    })
    expect(component.loading.value).toBe(false)
    expect(component.remoteBusy.value).toBe(false)
  })
})

it('bounds live messages independently of stored history', () => {
  component.chatHistory.value = Array.from({ length: 200 }, (_, index) => ({
    role: index % 2 ? 'bot' : 'user',
    content: 'older'
  }))
  const socket = send('newest question')
  socket.open()
  socket.receive({ reply: 'newest reply', done: true })
  expect(component.chatHistory.value).toHaveLength(200)
  expect(component.chatHistory.value.at(-1).content).toBe('newest reply')
})

describe('retained execution controls', () => {
  function begin(mode = 'chat') {
    const socket = send()
    socket.open()
    socket.receive({
      conversation_id: 'conversation',
      turn_id: 7,
      mode,
      context: { limited: true, included_turns: 2 }
    })
    return socket
  }
  function approval(socket) {
    const event = {
      type: 'approval',
      id: 'T7-1',
      turn_id: 7,
      name: 'set_route',
      status: 'awaiting_approval',
      approval_id: 'nonce',
      digest: 'digest',
      preview: { before: [], after: [{ name: 'test' }] }
    }
    socket.receive({ event })
    return event
  }
  it('shows current-turn context usage and replaces it after compression and reconnect', () => {
    const socket = begin()
    const usage = {
      type: 'context_usage',
      turn_id: 7,
      used_tokens: 214000,
      max_tokens: 475000,
      estimated: true,
      compactions: 0
    }
    socket.receive({ event: { ...usage, turn_id: 8 } })
    expect(component.contextUsage.value).toBeNull()
    socket.receive({ event: usage })
    expect(component.contextUsage.value).toEqual(usage)
    socket.receive({
      snapshot: {
        conversation_id: 'conversation',
        turn_id: 7,
        status: 'running',
        context_usage: { ...usage, used_tokens: 10000, compactions: 1 }
      }
    })
    expect(component.contextUsage.value.used_tokens).toBe(10000)
    expect(component.contextUsage.value.compactions).toBe(1)
    socket.receive({ reply: '完成', done: true })
    component.newConversation()
    expect(component.contextUsage.value).toBeNull()
  })
  it('keeps tool evidence separate from speculative drafts and final answers', () => {
    const socket = begin()
    socket.receive({ event: { type: 'answer_delta', turn_id: 7, text: '正在检查' } })
    const reply = component.chatHistory.value.at(-1)
    expect(reply.content).toBe('')
    expect(reply.draft).toBe('正在检查')
    socket.receive({ event: { type: 'answer_reset', turn_id: 7 } })
    const event = approval(socket)
    socket.receive({ event: { ...event, type: 'tool', status: 'verified', result: '保存成功' } })
    socket.receive({ reply: '路线已保存 [证据 T7-1]', done: true })
    expect(reply.draft).toBe('')
    expect(reply.content).toBe('路线已保存 [证据 T7-1]')
    expect(reply.events).toHaveLength(1)
    expect(reply.events[0].status).toBe('verified')
    expect(component.contextInfo.value).toEqual({ limited: true, included_turns: 2 })
  })
  it.each(['approve', 'reject'])(
    'sends only server-held confirmation identity for %s',
    async (action) => {
      const socket = begin()
      const event = approval(socket)
      await component.sendControl(action, event)
      expect(state.axios.post).toHaveBeenCalledWith(
        '/ai/conversations/conversation/turns/7/control',
        { action, approval_id: 'nonce', digest: 'digest' }
      )
      expect(component.loading.value).toBe(true)
      expect(socket.close).not.toHaveBeenCalled()
    }
  )
  it('waits for backend completion after stop and does not claim to undo a started write', async () => {
    const socket = begin()
    await component.sendControl('stop')
    expect(component.stopping.value).toBe(true)
    expect(component.loading.value).toBe(true)
    expect(state.axios.post).toHaveBeenCalledWith(
      '/ai/conversations/conversation/turns/7/control',
      { action: 'stop' }
    )
    socket.receive({ event: { type: 'tool', turn_id: 7, id: 'T7-1', status: 'accepted' } })
    socket.receive({ error: '已停止后续调用' })
    expect(component.loading.value).toBe(false)
    expect(component.chatHistory.value.at(-1).events[0].status).toBe('accepted')
  })
  it('shows partial mail acceptance and keeps the refused addresses visible', () => {
    const socket = begin()
    const result = '邮件服务只接受了部分收件地址，以下地址被拒收：mower@dotmail.com。请勿重复提交。'
    socket.receive({
      event: { type: 'tool', turn_id: 7, id: 'T7-1', status: 'partially_accepted', result }
    })
    const reply = component.chatHistory.value.at(-1)
    expect(component.eventStatus(reply.events[0], reply)).toBe('部分收件地址被拒收')
    expect(reply.events[0].result).toBe(result)
  })
  it('keeps controls available when their HTTP request fails', async () => {
    const socket = begin()
    state.axios.post.mockRejectedValueOnce(new Error('offline'))
    await component.sendControl('stop')
    expect(component.stopping.value).toBe(false)
    expect(component.controlBusy.value).toBe(false)
    expect(component.loading.value).toBe(true)
    expect(state.notice.error).toHaveBeenCalledOnce()
    expect(socket.close).not.toHaveBeenCalled()
  })
  it('marks restored approvals expired and refuses to send a control outside a live turn', async () => {
    restoreTurn({
      id: 7,
      user: '请求',
      assistant: '',
      status: 'interrupted',
      events: [{ status: 'awaiting_approval' }, { status: 'running' }]
    })
    const reply = component.chatHistory.value.at(-1)
    expect(component.eventStatus(reply.events[0], reply)).toBe('未执行（确认已失效）')
    expect(component.eventStatus(reply.events[1], reply)).toBe('结果待核实')
    await component.sendControl('approve', reply.events[0])
    expect(state.axios.post).not.toHaveBeenCalled()
  })
  it('continues the last interrupted turn with a fresh request ID and retained turn identity', () => {
    const socket = begin()
    const first = JSON.parse(socket.send.mock.calls[1][0])
    socket.receive({ error: '断线' })
    component.resumeIncompleteTurn(component.chatHistory.value.at(-1), 1)
    const next = FakeSocket.instances.at(-1)
    next.open()
    const retry = JSON.parse(next.send.mock.calls[1][0])
    expect(retry.continue_of).toBe(7)
    expect(retry.request_id).not.toBe(first.request_id)
    expect(retry.conversation_id).toBe('conversation')
    expect(retry.message).toBe(first.message)
  })
  it('uses the existing composer for empty continuation and blocks double sends', () => {
    const socket = begin()
    socket.receive({ error: '已停止', status: 'cancelled' })
    expect(component.continueMode.value).toBe(true)
    expect(component.canSend.value).toBe(true)
    component.sendMessage()
    component.sendMessage()
    expect(component.chatHistory.value).toHaveLength(4)
    expect(component.chatHistory.value[2].silent).toBe(true)
    const next = FakeSocket.instances.at(-1)
    next.open()
    const request = JSON.parse(next.send.mock.calls[1][0])
    expect(request.continue_of).toBe(7)
    expect(request.continue_instruction).toBeUndefined()
  })
  it('preserves the composer draft when switching between continuation and a new question', () => {
    const socket = begin()
    socket.receive({ error: '已停止', status: 'cancelled' })
    component.userInput.value = '先核对计划 A'
    component.composeNewQuestion.value = true
    expect(component.continueMode.value).toBe(false)
    expect(component.userInput.value).toBe('先核对计划 A')
    component.composeNewQuestion.value = false
    expect(component.continueMode.value).toBe(true)
    expect(component.userInput.value).toBe('先核对计划 A')
  })
  it.each(['继续', '继续处理'])(
    'maps typed %s to continuation after restoring a stopped turn',
    (text) => {
      restoreTurn({
        id: 9,
        user: '原始目标',
        assistant: '已有进度',
        status: 'cancelled',
        continued_from: 7
      })
      expect(component.chatHistory.value[0].silent).toBe(true)
      const socket = send(text)
      socket.open()
      const request = JSON.parse(socket.send.mock.calls[1][0])
      expect(request.continue_of).toBe(9)
      expect(component.userInput.value).toBe('')
    }
  )
  it('regenerates an interrupted summary without task continuation', () => {
    const socket = begin('summary')
    socket.receive({ error: '摘要生成中断' })
    component.resumeIncompleteTurn(component.chatHistory.value.at(-1), 1)
    const next = FakeSocket.instances.at(-1)
    next.open()
    const request = JSON.parse(next.send.mock.calls[1][0])
    expect(request.retry_of).toBe(7)
    expect(request.continue_of).toBeUndefined()
    expect(request.mode).toBe('summary')
  })
  it.each(['继续，但先不要发邮件', '继续处理：只分析剩余步骤', '继续 先核对状态'])(
    'sends %s as an explicit continuation requirement',
    (text) => {
      const first = begin()
      first.receive({ error: '已停止', status: 'cancelled', code: 'execution_stopped' })
      const socket = send(text)
      socket.open()
      const request = JSON.parse(socket.send.mock.calls[1][0])
      expect(request.continue_of).toBe(7)
      expect(request.continue_instruction).toBe(text)
      expect(component.chatHistory.value.at(-2).content).toBe(text)
      expect(component.chatHistory.value.at(-2).silent).toBe(false)
      expect(component.userInput.value).toBe('')
    }
  )
  it('sends any composer text as a continuation requirement and restores it from history', () => {
    restoreTurn({
      id: 7,
      user: '原目标',
      assistant: '',
      status: 'cancelled',
      continued_from: 6,
      continue_instruction: '先不要发邮件'
    })
    expect(component.chatHistory.value[0].content).toBe('先不要发邮件')
    expect(component.chatHistory.value[0].silent).toBe(false)
    component.userInput.value = '只核对计划 A'
    component.sendMessage()
    const socket = FakeSocket.instances.at(-1)
    socket.open()
    expect(JSON.parse(socket.send.mock.calls[1][0]).continue_instruction).toBe('只核对计划 A')
    expect(component.userInput.value).toBe('')
  })
  it('leaves an unrelated new question outside the continuation chain', () => {
    const first = begin()
    first.receive({ error: '已停止', status: 'cancelled' })
    component.composeNewQuestion.value = true
    const socket = send('换个话题，设备设置在哪里？')
    socket.open()
    const request = JSON.parse(socket.send.mock.calls[1][0])
    expect(request.continue_of).toBeUndefined()
    expect(request.continue_instruction).toBeUndefined()
  })
  it('renders a user stop without an error and keeps continuation available', () => {
    const socket = begin()
    socket.receive({ error: '已停止后续调用', status: 'cancelled', code: 'execution_stopped' })
    const stopped = component.chatHistory.value.at(-1)
    expect(stopped.error).toBe(false)
    expect(stopped.content).toContain('已停止，可继续处理')
    expect(component.isIncomplete(stopped)).toBe(true)
    expect(component.loading.value).toBe(false)
  })
  it.each([
    ['model_timeout', '模型响应超时'],
    ['model_connection', '模型服务连接失败'],
    ['model_error', '模型调用失败'],
    ['execution_error', '本轮处理失败']
  ])('preserves the %s distinction for live, reconnected and restored replies', (code, label) => {
    const socket = begin()
    socket.receive({ error: 'detail', status: 'interrupted', code })
    expect(component.chatHistory.value.at(-1).content).toContain(label)
    expect(component.chatHistory.value.at(-1).error).toBe(true)
    restoreTurn({
      id: 7,
      user: 'goal',
      assistant: 'partial',
      status: 'interrupted',
      failure: { code, message: 'detail' }
    })
    expect(component.chatHistory.value.at(-1).content).toContain(label)
    const next = send('继续')
    next.open()
    next.receive({
      snapshot: {
        conversation_id: 'conversation',
        turn_id: 8,
        status: 'interrupted',
        assistant: '',
        failure: { code, message: 'detail' }
      }
    })
    expect(component.chatHistory.value.at(-1).content).toContain(label)
  })
  it('does not adopt generated summaries until explicitly selected and supports clearing them', async () => {
    const socket = begin('summary')
    socket.receive({ reply: '摘要草稿', done: true })
    expect(state.axios.post).not.toHaveBeenCalled()
    expect(component.summarySource.value).toBe(0)
    await component.adoptSummary(component.chatHistory.value.at(-1))
    expect(state.axios.post).toHaveBeenLastCalledWith('/ai/conversations/conversation/summary', {
      turn_id: 7
    })
    expect(component.summarySource.value).toBe(7)
    await component.adoptSummary()
    expect(state.axios.post).toHaveBeenLastCalledWith('/ai/conversations/conversation/summary', {
      turn_id: null
    })
    expect(component.summarySource.value).toBe(0)
  })
  it('requests summary generation without sending the unsent draft', () => {
    const socket = begin()
    socket.receive({ reply: '回答', done: true })
    component.userInput.value = '保留草稿'
    component.requestSummary()
    const frame = JSON.parse(socket.send.mock.calls.at(-1)[0])
    expect(frame.mode).toBe('summary')
    expect(frame.message).not.toBe('保留草稿')
    expect(component.userInput.value).toBe('保留草稿')
  })
})

describe('composer attachments', () => {
  const metadata = { id: 'a'.repeat(32), name: 'run.log', kind: 'text', truncated: false }
  function file(name = 'run.log', type = 'text/plain') {
    return new File(['log evidence'], name, { type })
  }
  beforeEach(() => {
    state.axios.post.mockResolvedValue({ data: metadata })
  })
  it('uploads selected files and sends only IDs through the existing composer', async () => {
    const event = { target: { files: [file()], value: 'run.log' } }
    await component.pickFiles(event)
    expect(event.target.value).toBe('')
    expect(state.axios.post.mock.calls[0][0]).toContain('/ai/attachments')
    expect(state.axios.post.mock.calls[0][1].get('file').name).toBe('run.log')
    expect(component.canSend.value).toBe(true)
    const socket = send('')
    socket.open()
    const request = JSON.parse(socket.send.mock.calls[1][0])
    expect(request.message).toBe('请查看附件。')
    expect(request.attachment_ids).toEqual([metadata.id])
    expect(JSON.stringify(request)).not.toContain('log evidence')
    socket.receive({ turn_id: 1, conversation_id: 'conversation' })
    socket.receive({ reply: 'read', done: true })
    expect(component.draftAttachments.value).toEqual([])
    expect(component.chatHistory.value[0].attachments).toEqual([metadata])
  })
  it('restores attachments and text after admission rejection', async () => {
    await component.addFiles([file()])
    const socket = send('check file')
    socket.open()
    socket.receive({ error: '附件数量超限' })
    expect(component.draftAttachments.value[0].id).toBe(metadata.id)
    expect(component.userInput.value).toBe('check file')
    expect(component.canSend.value).toBe(true)
  })
  it('keeps ordinary text dragging and pasting unchanged', () => {
    const event = {
      type: 'dragenter',
      dataTransfer: { types: ['text/plain'] },
      clipboardData: { files: [] },
      preventDefault: vi.fn(),
      stopPropagation: vi.fn()
    }
    component.dragFiles(event)
    component.leaveFiles(event)
    component.dropFiles(event)
    component.pasteFiles(event)
    expect(event.preventDefault).not.toHaveBeenCalled()
    expect(state.axios.post).not.toHaveBeenCalled()
  })
  it('handles nested file dragging and clipboard files through upload', async () => {
    const event = {
      type: 'dragenter',
      dataTransfer: { types: ['Files'], files: [file()] },
      preventDefault: vi.fn(),
      stopPropagation: vi.fn()
    }
    component.dragFiles(event)
    component.dragFiles(event)
    component.leaveFiles(event)
    expect(component.fileDragDepth.value).toBe(1)
    await component.dropFiles(event)
    expect(component.fileDragDepth.value).toBe(0)
    await component.pasteFiles({
      clipboardData: { files: [file('second.txt')] },
      preventDefault: vi.fn()
    })
    expect(state.axios.post).toHaveBeenCalledTimes(2)
  })
  it('revokes image previews when removing a file', async () => {
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:preview')
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    state.axios.post.mockResolvedValue({ data: { ...metadata, name: 'screen.png', kind: 'image' } })
    await component.addFiles([file('screen.png', 'image/png')])
    expect(component.draftAttachments.value[0].preview).toBe('blob:preview')
    component.removeAttachment(component.draftAttachments.value[0])
    expect(revoke).toHaveBeenCalledWith('blob:preview')
    expect(state.axios.delete.mock.calls[0][0]).toContain(metadata.id)
    expect(component.draftAttachments.value).toEqual([])
  })
  it('discards an upload response after starting a new conversation', async () => {
    const { promise, resolve } = Promise.withResolvers()
    state.axios.post.mockReturnValue(promise)
    const uploading = component.addFiles([file()])
    expect(component.canSend.value).toBe(false)
    component.newConversation()
    resolve({ data: metadata })
    await uploading
    expect(component.draftAttachments.value).toEqual([])
  })
  it('retains existing files on failed upload and rejects oversized files locally', async () => {
    await component.addFiles([file()])
    state.axios.post.mockRejectedValue({ response: { data: { error: '不支持此格式' } } })
    await component.addFiles([file('binary.exe')])
    expect(state.notice.error).toHaveBeenCalledWith('不支持此格式')
    await component.addFiles([{ name: 'large', size: 2 * 1024 * 1024 + 1 }])
    expect(state.axios.post).toHaveBeenCalledTimes(2)
    expect(component.draftAttachments.value).toHaveLength(1)
  })
})

it('keeps the original continuation target when an attachment request is rejected', async () => {
  component.chatHistory.value = [
    { role: 'user', content: 'original goal' },
    { role: 'bot', content: 'partial', status: 'cancelled', turn_id: 7 }
  ]
  component.conversationId.value = 'conversation'
  const metadata = { id: 'a'.repeat(32), name: 'log.txt', kind: 'text', truncated: false }
  state.axios.post.mockResolvedValue({ data: metadata })
  await component.addFiles([new File(['evidence'], 'log.txt')])
  const socket = send('added requirement')
  socket.open()
  expect(JSON.parse(socket.send.mock.calls[1][0]).continue_of).toBe(7)
  socket.receive({ error: '附件数量超限' })
  expect(component.continuationTarget.value.turn_id).toBe(7)
  expect(component.userInput.value).toBe('added requirement')
  expect(component.draftAttachments.value[0].id).toBe(metadata.id)
})

describe('AI workspace', () => {
  it('toggles expanded history without hiding the conversation', () => {
    component.selectLayout('expanded')
    expect(component.sideHistory.value).toBe(true)
    component.toggleHistory()
    expect(component.sideHistory.value).toBe(false)
    expect(component.historyOpen.value).toBe(false)
    component.toggleHistory()
    expect(component.sideHistory.value).toBe(true)
  })
  it('preserves the running request, draft and attachments across layouts', async () => {
    const socket = send()
    socket.open()
    socket.receive({ reply: '处理中' })
    component.userInput.value = '补充要求'
    component.draftAttachments.value = [{ id: 'file', name: 'run.log' }]
    const messages = component.chatHistory.value
    const requests = socket.send.mock.calls.length
    for (const mode of ['expanded', 'floating', 'docked']) {
      component.selectLayout(mode)
      await flush()
      expect(component.chatHistory.value).toBe(messages)
      expect(component.userInput.value).toBe('补充要求')
      expect(component.draftAttachments.value[0].id).toBe('file')
      expect(component.loading.value).toBe(true)
    }
    expect(socket.send).toHaveBeenCalledTimes(requests)
    expect(socket.close).not.toHaveBeenCalled()
    expect(FakeSocket.instances).toHaveLength(1)
  })
  it('bounds panel resizing and releases pointer capture', () => {
    const handle = {
      setPointerCapture: vi.fn(),
      hasPointerCapture: () => true,
      releasePointerCapture: vi.fn()
    }
    const event = {
      button: 0,
      pointerId: 7,
      clientX: 720,
      currentTarget: handle,
      preventDefault: vi.fn()
    }
    component.startResize(event)
    component.moveResize({ pointerId: 8, clientX: 0 })
    expect(component.effectivePanelWidth.value).toBe(560)
    component.moveResize({ pointerId: 7, clientX: 0 })
    expect(component.effectivePanelWidth.value).toBe(640)
    component.endResize(event)
    component.moveResize({ pointerId: 7, clientX: 1000 })
    expect(component.effectivePanelWidth.value).toBe(640)
    component.resizeKey({ key: 'Home', preventDefault: vi.fn() })
    expect(component.effectivePanelWidth.value).toBe(400)
    component.resizeKey({ key: 'ArrowLeft', preventDefault: vi.fn() })
    expect(component.effectivePanelWidth.value).toBe(432)
    expect(handle.releasePointerCapture).toHaveBeenCalledWith(7)
  })
  it('shows hidden approval and completion until reopened', async () => {
    const socket = send()
    socket.open()
    props.show = false
    component.chatHistory.value.at(-1).events = [{ status: 'awaiting_approval' }]
    await flush()
    expect(component.backgroundStatus.value).toBe('等待确认')
    socket.receive({ reply: '已完成' })
    socket.receive({ done: true })
    await flush()
    expect(component.unreadResult.value).toBe(true)
    expect(component.backgroundStatus.value).toBe('已完成')
    props.show = true
    await flush()
    expect(component.unreadResult.value).toBe(false)
  })
  it('ignores stale preview responses and keeps preview errors retryable', async () => {
    const { promise, resolve } = Promise.withResolvers()
    state.axios.get.mockReturnValueOnce(promise)
    const old = component.inspectAttachment({ id: 'old', name: 'old.log' })
    state.axios.get.mockResolvedValueOnce({
      data: { id: 'new', name: 'new.log', kind: 'text', content: '<script>data</script>' }
    })
    await component.inspectAttachment({ id: 'new', name: 'new.log' })
    resolve({ data: { id: 'old', content: 'stale' } })
    await old
    expect(component.previewFile.value.content).toBe('<script>data</script>')
    state.axios.get.mockRejectedValueOnce(new Error('offline'))
    await component.inspectAttachment({ id: 'new', name: 'new.log' })
    expect(component.previewError.value).toContain('重试')
    state.axios.get.mockResolvedValueOnce({ data: { id: 'new', content: 'saved excerpt' } })
    await component.inspectAttachment(component.previewFile.value)
    expect(component.previewFile.value.content).toBe('saved excerpt')
    expect(FakeSocket.instances).toHaveLength(0)
  })
})

describe('income result handoff', () => {
  const draft = () => ({
    generation: 'page-generation',
    text: '检查原排班工休比',
    files: [{ name: 'income.txt', text: '{"workRestRatio":null}' }]
  })
  function uploadResult(id = 'income-file') {
    return { data: { id, name: 'income.txt', kind: 'text', truncated: false } }
  }
  it('handles the component draft prop, uploads bounded text and waits for the user to send', async () => {
    state.axios.post.mockResolvedValue(uploadResult())
    props.reviewDraft = draft()
    await flush()
    await flush()
    expect(emit).toHaveBeenCalledWith('review-consumed')
    expect(state.axios.post.mock.calls[0][0]).toContain('/ai/attachments')
    const uploaded = state.axios.post.mock.calls[0][1].get('file')
    expect(uploaded.name).toBe('income.txt')
    expect(await uploaded.text()).toBe('{"workRestRatio":null}')
    expect(component.userInput.value).toBe('检查原排班工休比')
    expect(component.draftAttachments.value[0].id).toBe('income-file')
    expect(FakeSocket.instances).toHaveLength(0)
    component.sendMessage()
    const socket = FakeSocket.instances.at(-1)
    socket.open()
    expect(JSON.parse(socket.send.mock.calls[1][0]).attachment_ids).toEqual(['income-file'])
  })
  it.each(['text', 'attachment', 'busy', 'disabled', 'old-generation'])(
    'keeps existing state and does not upload for %s',
    async (condition) => {
      if (condition === 'text') component.userInput.value = '原问题'
      if (condition === 'attachment') component.draftAttachments.value = [{ id: 'original' }]
      if (condition === 'busy') component.remoteBusy.value = true
      if (condition === 'disabled') state.mower.ai_assistant_enabled = false
      const review = draft()
      if (condition === 'old-generation') review.generation = 'old'
      await component.acceptIncomeReview(review)
      expect(state.axios.post).not.toHaveBeenCalled()
      if (condition === 'text') expect(component.userInput.value).toBe('原问题')
      if (condition === 'attachment')
        expect(component.draftAttachments.value[0].id).toBe('original')
      expect(FakeSocket.instances).toHaveLength(0)
    }
  )
  it.each(['generation', 'typed', 'new-conversation', 'disabled'])(
    'discards uploaded materials after %s changes during upload',
    async (condition) => {
      const { promise, resolve } = Promise.withResolvers()
      state.axios.post.mockReturnValue(promise)
      const uploading = component.acceptIncomeReview(draft())
      if (condition === 'generation')
        state.axios.defaults.headers.common['X-Mower-Config-Generation'] = 'new'
      if (condition === 'typed') component.userInput.value = '新问题'
      if (condition === 'new-conversation') component.newConversation()
      if (condition === 'disabled') state.mower.ai_assistant_enabled = false
      resolve(uploadResult())
      await uploading
      expect(component.draftAttachments.value).toEqual([])
      expect(component.userInput.value).toBe(condition === 'typed' ? '新问题' : '')
      expect(component.attachmentsBusy.value).toBe(false)
      expect(state.axios.delete).toHaveBeenCalledWith(
        expect.stringContaining('/ai/attachments/income-file'),
        { headers: { 'X-Mower-Config-Generation': 'page-generation' } }
      )
      expect(FakeSocket.instances).toHaveLength(0)
    }
  )
  it('rolls back all review attachments when a later upload fails or is truncated', async () => {
    state.axios.post
      .mockResolvedValueOnce(uploadResult('first'))
      .mockResolvedValueOnce({ data: { ...uploadResult('second').data, truncated: true } })
    const review = draft()
    review.files.push({ name: 'second.txt', text: '{}' })
    await component.acceptIncomeReview(review)
    expect(component.draftAttachments.value).toEqual([])
    expect(component.userInput.value).toBe('')
    expect(state.axios.delete).toHaveBeenCalledTimes(2)
    expect(state.notice.error).toHaveBeenCalledWith('排班检查材料未完整上传，请重试。')
  })
  it('rejects sending review attachments after a generation change', async () => {
    state.axios.post.mockResolvedValue(uploadResult())
    await component.acceptIncomeReview(draft())
    state.axios.defaults.headers.common['X-Mower-Config-Generation'] = 'new'
    component.sendMessage()
    expect(FakeSocket.instances).toHaveLength(0)
    expect(component.userInput.value).toBe('检查原排班工休比')
  })
})

// Render the client template so typing in the composer also exercises the history render effects.
function mountChat() {
  const { descriptor } = parse(readFileSync(new URL('./ChatBot.vue', import.meta.url), 'utf8'))
  const render = compile(descriptor.template.content, { hoistStatic: false })
  const node = (tag) => ({ tag, style: {}, children: [], parent: null })
  function remove(child) {
    if (!child.parent) return
    const siblings = child.parent.children
    siblings.splice(siblings.indexOf(child), 1)
    child.parent = null
  }
  const root = node()
  const renderer = createRenderer({
    createElement: node,
    createText: node,
    createComment: node,
    setText() {},
    setElementText() {},
    parentNode: (child) => child.parent,
    nextSibling: (child) => child.parent?.children[child.parent.children.indexOf(child) + 1],
    patchProp(el, key, _old, value) {
      el[key] = value
    },
    insert(child, parent, anchor) {
      remove(child)
      child.parent = parent
      parent.children.splice(
        anchor ? parent.children.indexOf(anchor) : parent.children.length,
        0,
        child
      )
    },
    remove
  })
  const view = proxyRefs(component)
  const app = renderer.createApp({ render: () => render(view, []) })
  const stub = () => null
  for (const name of [
    'NIcon',
    'NButton',
    'NInput',
    'NDropdown',
    'NPopconfirm',
    'NModal',
    'ChatContextUsage',
    'JumpToLatestButton'
  ])
    app.component(name, stub)
  app.component('ChatHistory', component.ChatHistory)
  const markdown = vi.spyOn(component.md, 'render')
  app.mount(root)
  onTestFinished(() => app.unmount())
  const all = (el) => [el, ...el.children.flatMap(all)]
  return { markdown, elements: (tag) => all(root).filter((el) => el.tag === tag) }
}

describe('chat message rendering', () => {
  it('keeps history out of composer updates and renders only the streaming reply', async () => {
    restoreTurn({ id: 1, user: '旧问题', assistant: '旧回复', status: 'complete' })
    const { markdown } = mountChat()
    expect(markdown).toHaveBeenCalledWith('旧回复')
    markdown.mockClear()
    component.userInput.value = '新问题'
    await flush()
    expect(markdown).not.toHaveBeenCalled()

    const socket = send('新问题')
    socket.open()
    socket.receive({ turn_id: 2 })
    await flush()
    markdown.mockClear()
    for (const text of ['**答', '复**']) {
      socket.receive({ event: { type: 'answer_delta', text, turn_id: 2 } })
      await flush()
    }
    expect(markdown.mock.calls).toEqual([['**答'], ['**答复**']])
    expect(markdown.mock.results[1].value).toContain('<strong>答复</strong>')
    socket.receive({ event: { type: 'answer_reset', turn_id: 2 } })
    await flush()
    socket.receive({ event: { type: 'answer_delta', text: '替换', turn_id: 2 } })
    await flush()
    expect(markdown).toHaveBeenLastCalledWith('替换')
  })

  it('keeps approval state and message order through cancellation and history trimming', async () => {
    const approval = { type: 'approval', id: 'check', status: 'awaiting_approval' }
    const turns = Array.from({ length: 100 }, (_, i) => ({
      id: i + 1,
      user: '问题',
      assistant: '回复' + (i + 1),
      status: 'complete',
      events: i === 0 ? [approval] : []
    }))
    component.restoreConversation({ id: 'conversation', turns })
    const { elements } = mountChat()
    const socket = send()
    socket.open()
    socket.receive({ turn_id: 101 })
    socket.receive({ event: { ...approval, turn_id: 101 } })
    await flush()
    expect(elements('details').map((el) => el.open)).toEqual([false, true])

    socket.receive({
      snapshot: { turn_id: 101, status: 'cancelled', assistant: '保留内容', events: [approval] }
    })
    await flush()
    expect(elements('details').map((el) => el.open)).toEqual([false])
    const bodies = elements('div').filter((el) => el.class === 'message-markdown')
    expect(bodies).toHaveLength(100)
    expect(bodies[0].innerHTML).toContain('回复2<')
    expect(bodies.at(-1).innerHTML).toContain('保留内容')
  })

  it('replaces same-length history and follows the last message until the reader scrolls up', async () => {
    restoreTurn({ id: 1, user: '问题', assistant: '旧回复', status: 'complete' })
    const { markdown } = mountChat()
    markdown.mockClear()
    restoreTurn({ id: 1, user: '问题', assistant: '新回复', status: 'complete' })
    await flush()
    expect(markdown.mock.calls).toEqual([['新回复']])
    const socket = send()
    socket.open()
    socket.receive({ turn_id: 2 })
    await flush()
    const history = { scrollHeight: 900, clientHeight: 300, scrollTop: 0 }
    component.historyRef.value = history
    socket.receive({ event: { type: 'answer_delta', turn_id: 2, text: '甲' } })
    await flush()
    expect(history.scrollTop).toBe(900)
    history.scrollTop = 100
    component.trackScroll()
    socket.receive({ event: { type: 'answer_delta', turn_id: 2, text: '乙' } })
    await flush()
    expect(history.scrollTop).toBe(100)
  })
})

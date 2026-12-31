import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import RecruitCommandBar from './RecruitCommandBar.vue'
import RecruitQuickChoice from './RecruitQuickChoice.vue'
import { currentSlots, liveState } from './liveSlots'
import RecruitSlotBoard, { slotTiming } from './RecruitSlotBoard.vue'

const render = (props = {}) =>
  renderToString(
    createSSRApp({
      render: () => h(RecruitSlotBoard, { slots: [], manualItems: [], poolRoster: {}, ...props })
    })
  )

const clean = (html) => html.replace(/ data-v-\w+/g, '')

// 按公招位拆开渲染结果：服务端渲染把动态类名写在前面，每段以该行的状态开头，例如「recruiting slot"」。
const slotRows = (html) => html.split(/<li class="is-(?=[a-z]+ slot")/).slice(1)

function slotRow(overrides) {
  return {
    slot: 1,
    state: 'unknown',
    observed_at: null,
    tags: null,
    tag_group_id: null,
    tag_observed_at: null,
    selected_tags: null,
    duration_minutes: null,
    started_at: null,
    expected_finish_at: null,
    last_result: null,
    link_status: null,
    ...overrides
  }
}

function boardRows(now = Date.now() / 1000) {
  return [
    slotRow({
      slot: 1,
      state: 'recruiting',
      observed_at: now - 300,
      tags: [
        { tag: '先锋干员' },
        { tag: '控场' },
        { tag: '近战位' },
        { tag: '输出' },
        { tag: '生存' }
      ],
      selected_tags: ['先锋干员', '控场'],
      duration_minutes: 540,
      started_at: now - 1800,
      expected_finish_at: now + 3600,
      last_result: { char_id: 'char_196_sunbr', name: '古米', stars: 4, observed_at: now - 7200 }
    }),
    slotRow({
      slot: 2,
      state: 'completed',
      observed_at: now - 120,
      expected_finish_at: now - 120,
      last_result: { char_id: 'char_103_angel', name: '能天使', stars: 6, observed_at: now - 60 }
    }),
    slotRow({
      slot: 3,
      state: 'available',
      observed_at: now - 60,
      tags: [{ tag: '高级资深干员' }, { tag: '治疗' }, { tag: '重装干员' }]
    }),
    slotRow({ slot: 4, state: 'locked', observed_at: now - 60 })
  ]
}

describe('公招位倒计时', () => {
  const now = 1793102400

  it('根据招募开始时间和预计完成时间计算倒计时及进度', () => {
    const timing = slotTiming(
      { state: 'recruiting', started_at: now - 1800, expected_finish_at: now + 3600 },
      now
    )
    expect(timing.text).toBe('剩余 01:00:00')
    expect(timing.progress).toBe(33)
    expect(timing.note).toContain('预计完成')
  })

  it('优先使用画面倒计时，缺少招募开始记录时仍显示剩余时间', () => {
    const timing = slotTiming(
      {
        state: 'recruiting',
        started_at: now - 1800,
        expected_finish_at: now + 3600,
        observed_finish_at: now + 1800,
        countdown_observed_at: now - 60
      },
      now
    )
    expect(timing.text).toBe('剩余 00:30:00')
    expect(timing.progress).toBe(50)
    expect(timing.note).toContain('倒计时记录于')
    expect(slotTiming({ state: 'recruiting', observed_finish_at: now + 60 }, now)).toEqual({
      text: '剩余 00:01:00',
      note: '完成时间根据游戏内倒计时推算',
      progress: null,
      finish: now + 60,
      remaining: 60
    })
  })

  it('倒计时结束时标明预计已完成，保留最近观察到的状态', async () => {
    expect(slotTiming({ state: 'recruiting', expected_finish_at: now }, now).progress).toBe(100)
    const html = clean(
      await render({
        slots: [slotRow({ state: 'recruiting', expected_finish_at: Date.now() / 1000 - 60 })]
      })
    )
    const column = slotRows(html)[0]
    expect(column).toContain('<span class="slot__state">招募中</span>')
    expect(column).toContain('class="slot__note"><span>预计已完成</span>')
    expect(column).toContain('已到预计完成时间，等待下次检查')
  })

  it('画面倒计时归零后，等游戏确认招募完成', async () => {
    const current = Date.now() / 1000
    const html = clean(
      await render({
        slots: [
          slotRow({
            state: 'recruiting',
            expected_finish_at: current + 3600,
            observed_finish_at: current - 1,
            countdown_observed_at: current - 60
          })
        ]
      })
    )
    expect(slotRows(html)[0]).toContain('<span class="slot__state">招募中</span>')
    expect(html).toContain('倒计时已结束，等待下次检查')
    expect(html).toContain('倒计时记录于')
  })

  it('无法确定完成时间时显示未知，缺少招募开始时间时只显示剩余时间', () => {
    expect(slotTiming({ state: 'recruiting', expected_finish_at: Number.NaN }, now).text).toBe(
      '暂无预计完成时间'
    )
    expect(slotTiming({ state: 'recruiting', expected_finish_at: now + 60 }, now)).toMatchObject({
      text: '剩余 00:01:00',
      progress: null
    })
  })

  it('区分完成、空闲、锁定和暂无记录', () => {
    expect(slotTiming({ state: 'completed', expected_finish_at: now - 60 }, now).text).toContain(
      '预计完成'
    )
    expect(slotTiming({ state: 'completed' }, now).text).toBe('待收取')
    expect(slotTiming({ state: 'available' }, now).text).toBe('可以开始招募')
    expect(slotTiming({ state: 'locked' }, now).text).toBe('升级人力办公室后解锁')
    expect(slotTiming({ state: 'unknown' }, now).text).toBe('尚未记录这个公招位的状态')
  })
})

describe('公招位', () => {
  it('取消从计算器带回的选法时清空预选，公招位恢复空闲且不提交任务', async () => {
    const tags = ['术师干员', '先锋干员', '近战位', '新手', '群攻']
    const commands = []
    const app = createSSRApp(
      {
        ...RecruitCommandBar,
        setup(props, context) {
          const board = RecruitCommandBar.setup(props, context)
          const row = board.rows.value[0]
          const choice = { key: row.key, slot: 1, tags: ['近战位', '群攻'], minutes: 540 }
          expect(board.canCarry({ ...choice, key: 'old' })).toBe(false)
          board.resumeChoice(choice)
          expect(board.editing.value.tags).toEqual(choice.tags)
          board.cancelEdit(row)
          expect(board.focused.value).toBeUndefined()
          board.startEdit(row)
          expect(board.editing.value.tags).toBeUndefined()
          board.cancelEdit(row)
          return board
        }
      },
      {
        overview: { slots: [slotRow({ state: 'available', tags })] },
        onCommand: (command) => commands.push(command)
      }
    )
    const html = clean(await renderToString(app))
    expect(commands).toEqual([])
    expect(html).toContain('已识别 5 个标签')
    expect(html).toContain('>空闲</span>')
    expect(html).not.toMatch(/待招募|等待 Mower 执行|class="undo"|清除已选标签/)
  })

  it('手动公招在原位确认，保留选中组合及其星级', async () => {
    const tags = ['高级资深干员', '输出']
    const props = {
      row: { slot: 1, tags, canStart: true, pending: { combinations: [{ tags, stars: 6 }] } },
      initial: [...tags].reverse(),
      roster: { char_103_angel: { owned: true, potential: 6 }, char_017_huang: { owned: false } }
    }
    const html = clean(await renderToString(createSSRApp(RecruitQuickChoice, props)))
    expect(html).toMatch(/class="submit"[^>]*>\s*确认招募\s*<span>09:00<\/span>/)
    expect(html).toContain('aria-label="6星"')
    expect(html.match(/aria-pressed="true"/g)).toHaveLength(3)
    expect(html).toContain('alt="满潜"')
    expect(html).toContain('aria-label="未持有"')
    expect(html).not.toContain('9h')
    expect(html).toContain('下一页可能获得的干员')
  })

  it.each([
    ['爆发', 230, '03:50', 'THRM-EX'],
    ['新手', 60, '01:00', '巡林者']
  ])(
    '计算器带回待处理公招位的「%s」时，确认时长与提交时长一致',
    async (tag, minutes, label, name) => {
      const pending = {
        slot: 1,
        id: 7,
        status: 'awaiting_choice',
        tags: ['爆发', '狙击干员', '特种干员', '远程位', '新手'],
        combinations: [{ tags: ['爆发'], stars: 4 }]
      }
      const choices = []
      const app = createSSRApp(
        {
          ...RecruitCommandBar,
          setup(props, context) {
            const board = RecruitCommandBar.setup(props, context)
            const row = board.rows.value[0]
            const choice = { key: row.key, slot: 1, tags: [tag], minutes }
            expect(board.canCarry(choice)).toBe(true)
            board.resumeChoice(choice)
            board.confirm(row, choice)
            return board
          }
        },
        { overview: { slots: [] }, manualItems: [pending], onChoose: (data) => choices.push(data) }
      )
      const html = clean(await renderToString(app))
      expect(html).toContain(name)
      expect(html).toContain(`class="submit">确认招募 <span>${label}</span>`)
      expect(choices).toEqual([{ id: 7, tags: [tag], minutes }])
    }
  )

  it('等待游戏确认手动招募时收起撤回和追加加急入口', async () => {
    const html = clean(
      await renderToString(
        createSSRApp(RecruitCommandBar, {
          overview: { slots: [] },
          manualItems: [
            {
              id: 7,
              slot: 2,
              status: 'queued',
              status_detail: 'starting',
              selected_tags: ['爆发'],
              duration_minutes: 230
            }
          ]
        })
      )
    )
    expect(html).toContain('Mower 执行中')
    expect(html).not.toContain('取消招募请求')
    expect(html).not.toContain('追加加急许可')
  })

  it('等待执行时保留已选标签和潜能，并提供追加加急与取消招募的独立入口', async () => {
    const html = clean(
      await renderToString(
        createSSRApp(RecruitCommandBar, {
          overview: {
            slots: [],
            base: { pool_roster: { char_240_wyvern: { owned: true, potential: 4 } } },
            recent_events: [{ kind: 'result_observed', payload: { char_id: 'char_240_wyvern' } }]
          },
          manualItems: [
            {
              id: 1,
              slot: 2,
              status: 'queued',
              selected_tags: ['先锋干员', '近战位'],
              duration_minutes: 540
            }
          ]
        })
      )
    )
    expect(html).toContain('等待 Mower 执行')
    expect(html).toContain('追加加急许可')
    expect(html).toContain('取消招募请求')
    expect(html).toContain('alt="4潜"')
    expect(html).toContain('香草')
  })

  it.each([{ slots: [] }, { slots: boardRows() }])(
    '标题旁保留检查公招位入口，物资行只显示库存 %#',
    async ({ slots }) => {
      const html = clean(
        await renderToString(createSSRApp(RecruitCommandBar, { overview: { slots } }))
      )
      const [header, stock] = html.split('id="recruit-resources"')
      expect(header).toContain('data-permit="check"')
      expect(header).toMatch(/<\/svg>\s*检查公招位/)
      expect(header.includes('slot-notice')).toBe(slots.length > 0)
      expect(stock).not.toContain('data-permit="check"')
    }
  )

  it('总览中的公招位显示「招募完成」', async () => {
    const html = clean(
      await renderToString(createSSRApp(RecruitCommandBar, { overview: { slots: boardRows() } }))
    )
    expect(html).toMatch(/<span class="live__state"[^>]*>招募完成<\/span>/)
  })

  it('跨次运行的倒计时匹配时，公招位和详情直接显示头像预测所用的标签', async () => {
    const now = Date.now() / 1000
    const overview = {
      slots: [
        slotRow({
          state: 'recruiting',
          observed_finish_at: now + 13726,
          link_status: 'recovered_unverified',
          forecast: { selected_tags: ['生存', '远程位'], duration_minutes: 540 }
        })
      ]
    }
    const row = liveState(currentSlots(overview, [])[0], null, now)
    expect(row.selected).toBeNull()
    expect(row.canStart).toBe(false)
    const card = clean(await renderToString(createSSRApp(RecruitCommandBar, { overview })))
    const detail = clean(await renderToString(createSSRApp(RecruitQuickChoice, { row })))
    for (const html of [card, detail]) {
      expect(html).toMatch(/>生存<.*>远程位</)
      expect(html).toContain('杰西卡')
      expect(html).not.toMatch(/上次选择|>候选<|确认招募/)
    }
    expect(detail).toContain('月禾')
    const [summary] = slotRows(clean(await render(overview)))
    expect(summary).toMatch(/生存.*远程位/)
    expect(summary).not.toMatch(/上次选择|保底|导入公招计算/)
  })

  it('按公招位顺序列出状态、标签、保底和候选头像', async () => {
    const html = clean(
      await render({
        slots: boardRows(),
        poolRoster: { char_423_blemsh: { owned: false, potential: null } }
      })
    )
    const labels = [...html.matchAll(/<span class="rc-sr">([1-4] 号公招位)<\/span>/g)].map(
      (m) => m[1]
    )
    expect(labels).toEqual(['1 号公招位', '2 号公招位', '3 号公招位', '4 号公招位'])
    const [recruiting, completed, available, locked] = slotRows(html)

    // 招募中：大字是剩余时间，下面是细进度条和完成时刻
    expect(recruiting.startsWith('recruiting slot"')).toBe(true)
    expect(recruiting).toContain('<span class="slot__state">招募中</span>')
    expect(recruiting).toMatch(/<span class="rc-sr">剩余 1:0[01]<\/span>/)
    expect(recruiting).toMatch(/class="rc-bar is-accent"[^>]*><i style="width:\d+%;"/)
    expect(recruiting).toMatch(/class="slot__note"><span>预计 \d\d:\d\d 完成<\/span>/)
    // 招募中只显示本次选中的标签
    expect(recruiting).toMatch(/<li class="rc-chip"[^>]*>\s*先锋干员\s*</)
    expect(recruiting).not.toContain('is-dim')
    expect(recruiting).toContain('先锋干员')
    expect(recruiting).toContain('将 1 号公招位的标签导入公招计算')
    expect(recruiting).toContain('data-tip="查看这组标签可能获得的干员"')
    expect(recruiting).toContain('5★ 保底')
    // 干员姓名可通过悬停和读屏查看。上次招募结果只在行首的悬停提示里显示。
    expect(recruiting).toContain('<li class="rc-portrait" data-tip="德克萨斯">')
    expect(recruiting).toContain('<span class="rc-sr">德克萨斯</span>')
    expect(recruiting).toMatch(/<p class="slot__head" data-tip="[^"]*上次获得「古米」（4★）/)
    expect(recruiting).not.toContain('/avatar/%E5%8F%A4%E7%B1%B3.webp')

    // 招募完成：大字直接写状态，进度条画满，写待收取
    expect(completed.startsWith('completed slot"')).toBe(true)
    expect(completed).toMatch(/<p class="[^"]*\bis-text\b[^"]*"[^>]*>(<!--\[-->)?招募完成/)
    expect(completed).not.toContain('slot__state')
    expect(completed).toContain('<i style="width:100%;"')
    expect(completed).toContain('class="slot__note"><span>待收取</span>')

    // 空闲且读到标签：大字是保底，按星级取色；稀有标签加粗，未持有的干员标 NEW
    expect(available.startsWith('available slot"')).toBe(true)
    expect(available).toContain('style="color:var(--rc-star-6);"')
    expect(available).toContain('6★ 必得')
    expect(available).toMatch(/class="[^"]*is-rare[^"]*"[^>]*>\s*高级资深干员\s*</)
    expect(available).toMatch(/data-tip="未持有"[^>]*>NEW<\/span>/)

    // 未解锁：大字只写状态
    expect(locked.startsWith('locked slot"')).toBe(true)
    expect(locked).toMatch(/<p class="[^"]*\bis-text\b[^"]*"[^>]*>(<!--\[-->)?未解锁/)
    expect(locked).not.toContain('slot__calc')
    expect(locked).not.toContain('slot__tags')

    expect(html.match(/class="slot-number"/g)).toHaveLength(4)
    expect(html).not.toMatch(/<p class="[^"]*slot__value"[^>]*><i class="n-icon/)
    expect(html).not.toContain('slot__last')
    expect(html).not.toContain('加急许可')
    expect(html).not.toMatch(/undefined|NaN/)
  })

  it('三星常驻的公招位只列标签，不显示保底和候选头像', async () => {
    const now = Date.now() / 1000
    const html = clean(
      await render({
        slots: [
          slotRow({
            slot: 1,
            state: 'recruiting',
            observed_at: now - 60,
            tags: [{ tag: '先锋干员' }, { tag: '费用回复' }],
            selected_tags: ['先锋干员', '费用回复'],
            duration_minutes: 540,
            started_at: now - 600,
            expected_finish_at: now + 3600
          })
        ]
      })
    )
    const [recruiting] = slotRows(html)
    expect(recruiting).toContain('先锋干员')
    expect(recruiting).not.toContain('slot__pool')
    expect(recruiting).not.toContain('3★ 及以上')
  })

  it('行内只写剩余时间和完成时刻，观察时间和招募时长放进悬停提示', async () => {
    const html = clean(await render({ slots: boardRows() }))
    const tips = [...html.matchAll(/<p class="slot__head"(?: data-tip="([^"]*)")?>/g)].map(
      (m) => m[1] ?? ''
    )
    expect(tips).toHaveLength(4)
    expect(tips[0]).toContain('预计完成')
    expect(tips[0]).toContain('招募时长 9 小时')
    expect(tips[1]).toContain('预计完成')
    expect(tips[2]).toContain('上次记录于')
    expect(tips[2]).not.toContain('可以开始招募')
    expect(tips[3]).toContain('升级人力办公室后解锁')
    expect(html).not.toContain('可以开始招募')
  })

  it('等待选择标签的公招位显示操作按钮，区分选择标签与等待执行', async () => {
    const rows = boardRows()
    const choosing = clean(
      await render({ slots: rows, manualItems: [{ id: 3, slot: 3, status: 'awaiting_choice' }] })
    )
    const pending = slotRows(choosing)[2]
    expect(pending.startsWith('pending slot"')).toBe(true)
    expect(pending).toMatch(/\bslot__action\b/)
    expect(pending).toContain('aria-label="3 号公招位，选择标签，6★ 必得"')
    expect(pending).toMatch(/n-button--warning-type/)
    expect(pending).toContain('选择标签')
    expect(pending).not.toContain('slot__state')
    expect(choosing.match(/\bslot__action\b/g)).toHaveLength(1)

    const queued = clean(
      await render({ slots: rows, manualItems: [{ id: 4, slot: 3, status: 'queued' }] })
    )
    expect(slotRows(queued)[2].startsWith('queued slot"')).toBe(true)
    expect(slotRows(queued)[2]).toContain('3 号公招位，等待执行')
  })

  it('等待执行的公招位只显示已提交的方案，悬停仍能查看上次记录于到的状态', async () => {
    const html = clean(
      await render({
        slots: boardRows(),
        manualItems: [
          {
            id: 4,
            slot: 1,
            status: 'queued',
            tags: ['高级资深干员', '近战位', '输出', '支援', '支援机械'],
            selected_tags: ['高级资深干员', '支援'],
            duration_minutes: 540,
            expected_star: 6
          }
        ]
      })
    )
    const [queued] = slotRows(html)
    expect(queued).toContain('1 号公招位，等待执行，6★ 组合')
    expect(queued).toMatch(/上次记录于 [^"]+ · 招募中/)
    expect(queued).toContain('高级资深干员')
    expect(queued).toContain('支援')
    expect(queued).not.toMatch(/先锋干员|控场|5★ 保底|德克萨斯|支援机械|slot__faces|rc-bar/)
  })

  it('没有任何记录时四行都写暂无记录，大字只有破折号', async () => {
    const html = clean(await render())
    const all = slotRows(html)
    expect(all).toHaveLength(4)
    for (const column of all) {
      expect(column.startsWith('unknown slot"')).toBe(true)
      expect(column).toContain('<span class="slot__state">暂无记录</span>')
      expect(column).toContain('尚未记录这个公招位的状态')
      expect(column).toMatch(
        /<p class="[^"]*\bslot__value\b[^"]*"[^>]*>(<!--\[-->)?—(<!--]-->)?<\/p>/
      )
    }
    expect(html).not.toMatch(/00:00:00|undefined|NaN/)
  })
})

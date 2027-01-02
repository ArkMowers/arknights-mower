import { describe, expect, it } from 'vitest'
import { getDailyStatusItems, hasDailyStatusTasks } from './dailyStatus'

describe('daily checklist selection', () => {
  it('lists only enabled tasks that have a game-day record, in the running log order', () => {
    const config = {
      skland_enable: true,
      check_mail_enable: true,
      event_sign_in_enable: false,
      report_enable: true,
      visit_friend_enable: true,
      maa_credit_fight: false
    }
    const records = {
      skland: 'done',
      mail: 'attempted',
      event_sign_in: 'done',
      report: 'pending',
      maa_credit_fight: 'done'
    }
    expect(getDailyStatusItems(config, records)).toEqual([
      { id: 'skland', title: '森空岛签到', state: 'done' },
      { id: 'mail', title: '领取邮件', state: 'attempted' },
      { id: 'report', title: '读取基报', state: 'pending' }
    ])
  })

  it('combines selected MAA rewards with records into one entry and ignores MAA mail', () => {
    const config = { maa_mail: true, maa_recruit: true, maa_orundum: true }
    expect(
      getDailyStatusItems(config, { maa_mail: 'pending', maa_recruit: 'done', maa_orundum: 'done' })
    ).toEqual([{ id: 'rewards', title: 'MAA 领取奖励', state: 'done' }])
    expect(getDailyStatusItems(config, { maa_recruit: 'done', maa_orundum: 'pending' })).toEqual([
      { id: 'rewards', title: 'MAA 领取奖励', state: 'pending' }
    ])
    expect(
      getDailyStatusItems(
        { maa_green_ticket_floor1: true },
        { maa_green_ticket_floor1: 'done', maa_recruit: 'pending' }
      )
    ).toEqual([{ id: 'rewards', title: 'MAA 领取奖励', state: 'done' }])
    expect(hasDailyStatusTasks({ maa_mail: true })).toBe(false)
    expect(hasDailyStatusTasks({ maa_signinevent: true })).toBe(true)
    expect(hasDailyStatusTasks({ visit_friend_enable: true })).toBe(true)
    expect(hasDailyStatusTasks({})).toBe(false)
  })
})

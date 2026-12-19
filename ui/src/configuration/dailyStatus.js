// 运行日志“今日任务”使用的任务选择：只列出已启用且有游戏日记录的日常任务。
import { findTask } from './catalog'
import { maaRewardFields } from './taskState'

const dailyStatusRecords = [
  ['skland', 'skland'],
  ['mail', 'mail'],
  ['event-sign-in', 'event_sign_in'],
  ['report', 'report'],
  ['visit', 'visit_friend'],
  ['credit-fight', 'maa_credit_fight']
]
// MAA 邮件奖励没有游戏日记录，不参与领取奖励的判断。
const dailyMaaRewardFields = maaRewardFields.filter((key) => key !== 'maa_mail')

const enabled = (config, id) => Boolean(config[findTask(id).enable])

export function hasDailyStatusTasks(config) {
  return (
    dailyStatusRecords.some(([id]) => enabled(config, id)) ||
    dailyMaaRewardFields.some((key) => Boolean(config[key]))
  )
}

export function getDailyStatusItems(config, records) {
  const items = dailyStatusRecords
    .filter(([id, record]) => enabled(config, id) && records[record])
    .map(([id, record]) => ({ id, title: findTask(id).title, state: records[record] }))
  const rewards = dailyMaaRewardFields
    .filter((key) => Boolean(config[key]) && records[key])
    .map((key) => records[key])
  if (rewards.length)
    items.push({
      id: 'rewards',
      title: findTask('rewards').title,
      state: rewards.every((state) => state === 'done') ? 'done' : 'pending'
    })
  return items
}

export const maaRewards = [
  { key: 'maa_mail', label: '领取所有邮件奖励' },
  { key: 'maa_recruit', label: '进行每日免费单抽', help: '使用限定寻访赠送的每日免费单抽。' },
  { key: 'maa_orundum', label: '领取幸运墙合成玉' },
  { key: 'maa_mining', label: '领取限时开采许可合成玉' },
  { key: 'maa_specialaccess', label: '领取赠送月卡奖励' },
  {
    key: 'maa_signinevent',
    label: '领取限时签到活动奖励',
    help: '仅支持常见横向签到版型，不含新春等特殊版型。没有活动时自动跳过。'
  }
]

export const ticketStores = [
  {
    label: '绿票 · 第一层',
    items: [{ key: 'maa_green_ticket_floor1', label: '全部商品' }]
  },
  {
    label: '绿票 · 第二层',
    hint: '当月买空第一层后解锁。',
    items: [
      { key: 'maa_green_ticket_floor2_headhunting_permit', label: '寻访凭证' },
      { key: 'maa_green_ticket_floor2_recruitment_permit', label: '招聘许可' }
    ]
  },
  {
    label: '黄票',
    hint: '两项都选时先买空寻访凭证。黄票不够买空时，两项都不兑换。',
    items: [
      { key: 'maa_yellow_ticket_headhunting_permit', label: '寻访凭证' },
      { key: 'maa_yellow_ticket_module_data_block', label: '模组数据块' }
    ]
  },
  {
    label: '红票',
    items: [{ key: 'maa_red_ticket_module_data_block', label: '模组数据块' }]
  }
]

export const ticketFields = ticketStores.flatMap(({ items }) => items.map(({ key }) => key))
export const awardFields = [...maaRewards.map(({ key }) => key), ...ticketFields]

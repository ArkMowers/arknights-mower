// 任务配置与设置两个页面共用的目录。
// 任务配置回答“Mower 做什么、什么时候做、怎么做”，设置回答“Mower 怎样连接和运行、自身如何表现”。
// 每个条目有稳定的 id（侧栏快捷入口等已保存的偏好使用）和页面地址中的 path。
import { createSettingsMatcher, settingsSearchText } from '@/utils/settingsSearch'
import { localMumuSettings } from '@/utils/deviceSettings'

export const TASKS_PATH = '/tasks'
export const SETTINGS_PATH = '/settings'

// 任务按 Mower 实际执行的节奏分组：基建任务随排班持续进行；距下一项基建任务不少于 9 分钟时，
// 先处理每个游戏日一次的事项，再处理按间隔重复的任务；执行时段内运行空闲长任务。
export const taskGroups = [
  {
    id: 'base',
    title: '基建运转',
    rhythm: '随排班执行',
    description: '由基建调度安排：跑单、线索与加工随基建任务进行，救急与专精在条件满足时接手。',
    link: { title: '排班编辑', to: '/plan-editor' }
  },
  {
    id: 'daily',
    title: '每日事项',
    rhythm: '每个游戏日一次',
    description:
      '每天 04:00（北京时间）刷新后，在基建空档中各执行一次；完成情况显示在运行日志的“今日任务”中。'
  },
  {
    id: 'periodic',
    title: '定期任务',
    rhythm: '按间隔重复',
    description: '在基建空档中按各自的间隔重复执行。',
    link: { title: '日常任务间隔', to: '/settings/run#rhythm' }
  },
  {
    id: 'idle',
    title: '空闲时段',
    rhythm: '指定时段',
    description: '在执行时段内利用基建空档运行，下一项基建任务到来前停止。'
  }
]

// enable 描述任务的开关：字段名表示普通开关；'rewards' 为 MAA 奖励和凭证兑换的汇总开关；
// 'event-shop' 写入活动商店设置；always 与 entries 表示没有开关、随排班或逐条配置执行。
// related 列出与任务配合的其他页面；primary 表示任务的主要配置在那里。
const taskDefinitions = [
  {
    id: 'runorder',
    path: 'run-order',
    group: 'base',
    title: '跑单',
    enable: 'always',
    description: '贸易站订单完成前换上跑单干员，交付后换回原班。',
    keywords:
      '跑单前置延时 葛朗台跑单 葛朗台缓冲时间 无人机跑单 跑单前返回主界面 跑单网络自适应 贸易站 订单',
    related: [{ title: '排班编辑', to: '/plan-editor', description: '跑单人选与贸易站订单' }]
  },
  {
    id: 'clue',
    path: 'clue',
    group: 'base',
    title: '线索搜集与交流',
    enable: 'enable_party',
    description: '搜集、交流和赠送线索，并领取信息板上的信用。',
    keywords: '线索 收集 交流 赠送 雷锋模式 信息板 上周结算 本周信用 领取信息板信用 会客室',
    related: [
      {
        title: '信用商店购物',
        to: '/tasks/credit-shop',
        description: '购物缺少信用时领取信息板信用'
      }
    ]
  },
  {
    id: 'shop',
    path: 'credit-shop',
    group: 'base',
    title: '信用商店购物',
    enable: 'maa_mall_enable',
    description: '按性价比在信用商店购物。',
    keywords:
      '购物 采购 商店 信用商店 信用 按需领取信用 按性价比购物 性价比阈值 购物性价比阈值 理智/信用 优先购买 黑名单 Mower',
    related: [
      { title: '线索搜集与交流', to: '/tasks/clue', description: '信息板信用的领取方式' },
      { title: '访问好友', to: '/tasks/visit', description: '每日收取好友基建信用' }
    ]
  },
  {
    id: 'workshop',
    path: 'workshop',
    group: 'base',
    title: '加工站合成',
    enable: 'entries',
    description: '按加工配置安排干员合成材料，每条配置可以单独启用。',
    keywords: '加工 合成 材料 成品 无缝合成 加工站 库存条件 库存上限 库存下限'
  },
  {
    id: 'training',
    path: 'mastery',
    group: 'base',
    title: '技能专精',
    enable: 'enable_mastery',
    description: '在训练室自动进行技能专精。',
    keywords: '自动合成 自动专精 MAA 干员培养 精英化 基础技能 养成规划 训练室 保存专精收取截图',
    related: [
      {
        title: '养成规划',
        to: '/mastery-recommendation',
        description: '专精计划、自动合成与 MAA 干员培养',
        primary: true
      }
    ]
  },
  {
    id: 'base',
    path: 'rescue',
    group: 'base',
    title: '自动救急',
    enable: 'automatic_rescue_enable',
    description: '多组主班心情过低时临时改用救急排班，恢复后交还正常排班。',
    keywords: '救急 救急排班 换班 排班 轮班 心情过低',
    related: [
      {
        title: '救急排班',
        to: '/rescue-plan-editor',
        description: '救急期间的工作驻员、跑单人选、宿管与菲亚梅塔',
        primary: true
      }
    ]
  },
  {
    id: 'skland',
    path: 'skland',
    group: 'daily',
    title: '森空岛签到',
    enable: 'skland_enable',
    description: '通过森空岛为所选账号、游戏和区服签到。',
    keywords: '森空岛 签到 终末地 官服 Bilibili B服 测试签到',
    related: [
      { title: '森空岛签到统计', to: '/record/skland', description: '每月签到奖励与失败记录' }
    ]
  },
  {
    id: 'event-sign-in',
    path: 'event-sign-in',
    group: 'daily',
    title: '活动签到',
    enable: 'event_sign_in_enable',
    description: '补领签到活动中已解锁且尚未领取的奖励。',
    keywords: '活动 签到 登录天数 七日 十日 十四日 十五日 7天 10天 14天 15天 奖励 补领'
  },
  {
    id: 'mail',
    path: 'mail',
    group: 'daily',
    title: '领取邮件',
    enable: 'check_mail_enable',
    description: '领取游戏内邮件中的奖励。',
    keywords: '邮件 领取 游戏内邮件 跳过清除已读'
  },
  {
    id: 'visit',
    path: 'visit',
    group: 'daily',
    title: '访问好友',
    enable: 'visit_friend_enable',
    description: '访问好友基建，收取当天的信用。',
    keywords: '访友 好友 信用 Mower',
    related: [
      { title: '信用商店购物', to: '/tasks/credit-shop', description: '使用收取的信用购物' }
    ]
  },
  {
    id: 'credit-fight',
    path: 'credit-fight',
    group: 'daily',
    title: '信用作战',
    enable: 'maa_credit_fight',
    description: '借助战完成一次 OF-1，获得信用。',
    keywords: '信用作战 编队 队伍 助战 OF-1'
  },
  {
    id: 'rewards',
    path: 'maa-rewards',
    group: 'daily',
    title: 'MAA 领取奖励',
    enable: 'rewards',
    description: '领取邮件和活动奖励，用绿票、黄票或红票兑换所选商品。',
    keywords:
      '邮件奖励 免费单抽 幸运墙 合成玉 限时开采许可 赠送月卡 五周年月卡 限时签到活动奖励 每月凭证兑换 绿票 黄票 红票 寻访凭证 招聘许可 模组数据块'
  },
  {
    id: 'report',
    path: 'report',
    group: 'daily',
    title: '读取基报',
    enable: 'report_enable',
    description: '读取当天的基建报告，用于基建报表与收益统计。',
    keywords: '日报 报告 基建报告 基报',
    related: [
      { title: '基建报表', to: '/record/report', description: '折算收益、订单分布与逐日明细' },
      {
        title: '材料价值与基报收益',
        to: '/settings/data#income',
        description: '计算收益时使用的材料价值'
      }
    ]
  },
  {
    id: 'stage-plan',
    path: 'stage-plan',
    group: 'periodic',
    title: '刷理智',
    enable: 'stage_plan_enable',
    description: '按周计划刷每天的关卡。',
    keywords:
      '刷图 复刻SS活动 普通战斗关 关卡 战斗 周计划 方案 理智药 临期 药 有效期 库存 库存选关 上报至企鹅物流 上报至一图流 关卡体力默认值 每次吃药 用完理智药的日期 执行方式 MAA Mower'
  },
  {
    id: 'event-shop',
    path: 'event-shop',
    group: 'periodic',
    title: '活动商店兑换',
    enable: 'event-shop',
    description: '兑换当期 SS 活动商店的有限商品。',
    keywords:
      '活动 商店 兑换 商品黑名单 复刻 SS 信物 家具 皮肤 有限商品 无限商品 结束后方案 定时切换',
    related: [{ title: '刷理智', to: '/tasks/stage-plan', description: '兑换完毕后切换到的方案' }]
  },
  {
    id: 'recruit',
    path: 'recruit',
    group: 'periodic',
    title: '公开招募',
    enable: 'recruit_enable',
    description: '按阈值和策略自动招募。',
    keywords:
      '招募 招聘 公招券 启动间隔 检查间隔 三星招募阈值 五星招募策略 手动选择 自动选择 五星词条组合唯一时自动选择 保留支援机械标签 自动招募未满潜支援机械 森空岛干员缓存'
  },
  {
    id: 'trust',
    path: 'trust',
    group: 'periodic',
    title: '自动切换信赖',
    enable: 'trust_rotation_enable',
    description: '定期检查基建副手和活动室，换上信赖较低的干员。',
    keywords: '信赖 副手 活动室 优先信赖阈值 检查间隔'
  },
  {
    id: 'depot',
    path: 'depot',
    group: 'periodic',
    title: '仓库物品混合读取',
    enable: 'maa_depot_enable',
    description: '读取仓库材料，结果用于材料库存和养成计划。',
    keywords: '仓库 扫描 库存 混合读取 材料',
    related: [{ title: '仓库', to: '/record/depot', description: '读取结果与历史记录' }]
  },
  {
    id: 'long',
    path: 'long',
    group: 'idle',
    title: '空闲长任务',
    enable: 'maa_rg_enable',
    description: '在执行时段内运行集成战略、保全派驻、生息演算等长时间任务。',
    keywords: [
      '大型任务 执行时段 默认任务类型 任务参数 配置类型 夜间 空闲',
      '卫戍协议 个人极速模拟 策略刻章 金章 彩章 三胜 六胜 刷等级 刷取局数 不限 重新计数并继续 重新核对并继续',
      '集成战略 保全派驻 生息演算 隐秘战线 肉鸽主题 开局分队 开局职业组 开局干员 难度 策略 开始时间 停止时间',
      '凹开局干员直升精二 只凹开局干员直升精二，不进行作战 开局干员使用助战 开局干员使用非好友助战 月度小队自动切换 将月度小队通信也作为切换依据 深入调查自动切换 刷新商店（指路鳞） 坍缩范式',
      '到达险路恶敌前停止 肉鸽等级刷满后停止 投资源石锭 源石锭投资满时停止 投资模式启用购物、招募、进2层 烧水时启用购物 烧水分队 第一层远见板子 凹开局板子 刷开局期望奖励 目标襁褓动物 目标常乐节点',
      '关卡 导能单元 导入作业 作业信息 普通自动战斗 悖论模拟 ParadoxCopilot Copilot 作业编号 作业队列 突袭 自动编队 助战',
      '沙洲遗闻 重启锚点 支援道具名称 增加方式 单次最大组装轮数 超时时长 选择路线'
    ].join(' ')
  }
]

// 设置分类按“用户来这里要做什么”划分。overview 把它们排成三组：先是 Mower 怎样连接和运行，
// 再是怎样与外部保持联系，最后是 Mower 自身的界面与维护。
export const settingsGroups = [
  { id: 'run', title: '连接与运行' },
  { id: 'reach', title: '通知与外部服务' },
  { id: 'app', title: '界面与维护' }
]

// 每个分类有页面内的分组锚点（anchors）。搜索按分组的标题和关键词匹配，结果直接打开到那一组；
// 分类的关键词由它的分组汇总而来。when 表示分组只在部分运行环境中出现。
// rows 是分组中的设置项，写页面上这一行的名称，keywords 是它的别名，when 与分组相同：查询命中
// 某一项而不是分组名称时，结果写出这一项，打开后滚到这一行并标出。名称随设置变化的行写默认的名称。
const sectionDefinitions = [
  {
    id: 'device',
    path: 'device',
    group: 'run',
    title: '连接与启动',
    shortTitle: '连接',
    description: '选择模拟器或设备，设置截图、触控和游戏启动方式。',
    keywords: '设备 连接 模拟器 ADB',
    anchors: [
      {
        id: 'target',
        title: '模拟器与设备',
        keywords:
          'MuMu 应用分身 分身编号 后台保活 雷电 夜神 BlueStacks AVD Waydroid redroid Genymotion 实体设备 检测实例 测试连接 选择实例 安装目录 多开 ADB 地址 端口 服务器 官服 B服 Bilibili'
      },
      {
        id: 'mumu-ads',
        title: 'MuMu 广告设置',
        keywords:
          '去广告 开屏图 消息中心 消息推送 通知气泡 模拟器渠道 发行渠道 明日方舟 阴阳师 fchannel 遥测屏蔽 数据上报 使用统计 错误报告 hosts 限制 MuMu 更新 自动更新 更新器 防火墙',
        when: ({ mumuAds }) => mumuAds === true
      },
      {
        id: 'capture',
        title: '截图与触控',
        rows: ['截图后端', '触控后端', '旋转截图', '截图命令'],
        keywords: '截图 触控 触摸 MuMu IPC DroidCast maatouch minitouch 旋转截图 截图命令',
        when: ({ android }) => !android
      },
      {
        id: 'performance',
        title: '设备性能',
        rows: [{ label: '设备性能适配', keywords: '性能适配 游戏性能测试' }],
        keywords: '性能适配 极高 高 中 低 CPU 内存 游戏性能测试'
      },
      {
        id: 'recovery',
        title: '超时与重连',
        rows: [
          '启动保护时间',
          '连接超时',
          '最大重试次数',
          '重试间隔',
          '关停上限',
          '状态检测超时',
          { label: '模拟器老板键', keywords: '老板键 隐藏窗口' },
          '老板键延迟'
        ],
        keywords:
          '恢复 超时 重试 连接超时 最大重试次数 重试间隔 关停上限 状态检测超时 启动保护时间 老板键 老板键延迟 隐藏窗口',
        when: ({ android }) => !android
      },
      {
        id: 'launch',
        title: '启动游戏',
        rows: ['启动方式', '点击坐标', '启动命令'],
        keywords: '启动游戏 adb 命令 点击屏幕 点击坐标 启动命令 自定义命令启动',
        when: ({ android }) => !android
      }
    ]
  },
  {
    id: 'maa',
    path: 'maa',
    group: 'run',
    title: 'MAA',
    description: '配置 MAA 连接和更新，用于刷理智、信用作战等任务。',
    keywords: 'MAA',
    anchors: [
      {
        id: 'maa-connection',
        title: 'MAA 位置与连接',
        rows: ['MAA 目录', '连接配置', '触控模式', '检查连接'],
        keywords: 'MAA目录 MAA 目录 连接配置 触控模式 maatouch minitouch adb 测试连接 @app/MAA',
        when: ({ managed }) => !managed
      },
      {
        id: 'maa-theme',
        title: '游戏主题',
        rows: ['日常任务结束后恢复主题', '目标主题'],
        keywords: '恢复主题 日常结束后 日常任务结束后恢复主题 目标主题 游戏主题'
      },
      {
        id: 'maa-update',
        title: 'MAA 更新',
        keywords:
          'MAA 更新 下载 安装 MAA 本体 MAA 资源 自动检查更新 自动更新 正式版 公测版 更新源 下载源 GitHub Mirror酱 CDK'
      }
    ]
  },
  {
    id: 'intervals',
    path: 'run',
    group: 'run',
    title: '运行',
    shortcutTitle: '运行设置',
    description: '设置任务启动方式、执行间隔和空闲操作。',
    keywords: '运行节奏 什么时候开始 多久执行一次 两项任务之间',
    anchors: [
      {
        id: 'start',
        title: '开始',
        rows: ['启动后自动开始任务'],
        keywords: '启动后自动开始任务 自动开始 开机',
        when: ({ managed }) => !managed
      },
      {
        id: 'rhythm',
        title: '执行频率',
        rows: [{ label: '日常任务间隔', keywords: '执行间隔' }],
        keywords: '日常任务间隔 执行间隔 MAA 日常 刷理智 活动商店兑换 仓库扫描 制造站补货 小时'
      },
      {
        id: 'idle',
        title: '任务之间',
        rows: [
          {
            label: '任务结束后',
            keywords: '空闲动作 返回设备桌面 返回桌面 返回首页 退出游戏 关闭模拟器 省电'
          },
          '关闭 MuMu 12 时断开该实例的 ADB 连接'
        ],
        keywords:
          '任务结束后 空闲动作 空闲 返回设备桌面 返回桌面 返回首页 退出游戏 关闭模拟器 省电 功耗 关闭MuMu模拟器12时断开该实例的adb连接 adb disconnect',
        when: ({ managed, android }) => !managed && !android
      },
      {
        id: 'process',
        title: '进程',
        rows: [
          { label: '保留任务队列', keywords: '重启续接' },
          { label: '重置运行缓存', keywords: '重启 Mower 进程' },
          { label: '关闭当前实例', keywords: '结束 Mower 进程' }
        ],
        keywords: '重启续接 重启 Mower 进程 结束 退出 进程操作',
        when: ({ android, relay }) => !android && !relay
      }
    ]
  },
  {
    id: 'mower-notifications',
    path: 'notifications',
    group: 'reach',
    title: '通知',
    shortcutTitle: '通知设置',
    description: '通过邮件接收任务报告、警告和错误提醒。',
    keywords: '通知 提醒 邮件',
    anchors: [
      {
        id: 'email',
        title: '邮件提醒',
        rows: [
          '启用邮件提醒',
          { label: '通知等级', keywords: 'INFO WARNING ERROR' },
          '异常邮件附带截图'
        ],
        keywords: '邮件 邮件提醒 邮件通知 通知等级 INFO WARNING ERROR 异常邮件附带截图'
      },
      {
        id: 'sender',
        title: '发件邮箱',
        rows: [
          '邮箱类型',
          'SMTP 服务器',
          '加密方式',
          '端口号',
          'QQ 邮箱',
          '授权码',
          { label: '发件测试', keywords: '发送测试邮件' }
        ],
        keywords:
          '发件邮箱 发件人 QQ邮箱 授权码 自定义邮箱 SMTP SMTP服务器 加密方式 SSL/TLS STARTTLS 端口号 账号 密码 测试邮件'
      },
      {
        id: 'content',
        title: '收件与内容',
        rows: ['收件人', '标题前缀', { label: '时差修正', keywords: '时区' }],
        keywords: '收件人 标题前缀 时差修正 时区'
      }
    ]
  },
  {
    id: 'accounts',
    path: 'accounts',
    group: 'reach',
    title: '账号与服务',
    shortTitle: '账号',
    description: '管理森空岛账号、一图流同步和 AI 模型服务。',
    keywords: '账号',
    anchors: [
      {
        id: 'skland-accounts',
        title: '森空岛账号',
        rows: [{ label: '登录验证', keywords: '测试账号 森空岛账号' }],
        keywords: '森空岛 森空岛账号 签到 测试 手机号 密码'
      },
      {
        id: 'yituliu',
        title: '一图流干员同步',
        rows: ['同步状态', '干员只写 PAT', { label: '手动同步', keywords: '立即同步' }],
        keywords: '一图流 一图流干员同步 只写 PAT OAuth token access_token 同步 干员练度'
      },
      {
        id: 'ai',
        title: 'AI 模型服务',
        rows: [
          '模型服务',
          'DeepSeek 模型',
          '接口地址',
          'API 协议',
          '模型名称',
          '上下文长度',
          'API 密钥'
        ],
        keywords:
          'Mower AI 助手 AI 模型 DeepSeek OpenAI 本地模型 在线模型 中转商 接口地址 模型名称 API 密钥 协议 Responses Chat Completions 上下文 token'
      }
    ]
  },
  {
    id: 'network',
    path: 'network',
    group: 'reach',
    title: '网络与远程访问',
    shortTitle: '网络',
    description: '配置下载代理和远程访问方式。',
    keywords: '网络',
    anchors: [
      {
        id: 'proxy',
        title: '代理与下载',
        rows: [
          { label: '全局网络代理', keywords: 'socks5 http' },
          { label: 'GitHub 下载代理站点', keywords: '镜像 ghfast' },
          { label: 'GitHub Token', keywords: 'Token 权限设置' },
          { label: 'GitHub 连接', keywords: '测试连接' }
        ],
        keywords:
          '代理 网络代理 全局网络代理 下载代理 下载源 GitHub 下载代理站点 GitHub Token 镜像 ghfast 测试连接 socks5 http',
        when: ({ extraVisible }) => extraVisible
      },
      {
        id: 'access',
        title: '访问端口与 Token',
        rows: ['端口', 'Token'],
        keywords:
          '访问 端口 Token 远程连接 网页访问 本机访问 监听地址 局域网 直连 VPN IPv4 web-bind.txt',
        when: ({ webAccessEditable }) => webAccessEditable
      },
      {
        id: 'relay',
        title: '远程访问（中转）',
        rows: ['启用中转', '中转凭据', '登录用户名', '登录密码', '连接状态', '远程访问链接'],
        keywords: '远程访问 中转 凭据 中转凭据 登录用户名 登录密码',
        when: ({ webAccessEditable, relay }) => webAccessEditable && !relay
      }
    ]
  },
  {
    id: 'mower-interface',
    path: 'interface',
    group: 'app',
    title: '界面',
    shortcutTitle: '界面设置',
    description: '调整界面外观、运行日志布局和桌面窗口行为。',
    keywords: '外观 显示',
    anchors: [
      {
        id: 'theme',
        title: '主题与缩放',
        rows: [
          { label: '显示主题', keywords: '主题 暗色 亮色 深色 浅色 跟随系统' },
          { label: '界面缩放', keywords: '缩放 字体大小' },
          { label: '平滑滚动', keywords: '滚动 滚轮' },
          { label: '任务配置与设置合为一页', keywords: '合为一页 一滑到底 合并页面' }
        ],
        keywords:
          '主题 显示主题 暗色 亮色 深色 浅色 跟随系统 界面缩放 缩放 字体大小 平滑滚动 滚动 滚轮 合为一页 一滑到底 任务配置与设置 合并页面'
      },
      {
        id: 'log',
        title: '运行日志',
        rows: [
          { label: '任务列表显示', keywords: '头像 干员名' },
          { label: '运行日志布局', keywords: '编辑布局' },
          '运行日志背景图'
        ],
        keywords: '运行日志 任务列表显示 头像 干员名 运行日志布局 编辑布局 背景图 运行日志背景图'
      },
      {
        id: 'version',
        title: '版本显示',
        rows: [
          { label: '软件版本显示', keywords: '版本号 版本类型 版本类型语言' },
          { label: '版本水印', keywords: '水印' }
        ],
        keywords:
          '软件版本显示 版本号 版本类型 版本类型语言 版本水印 显示水印 隐藏水印 源码部署 公测版 开发版 正式版'
      },
      {
        id: 'decoration',
        title: '节日装饰',
        rows: ['万圣节装饰', '圣诞节装饰'],
        keywords: '万圣节 巫异盛宴 圣诞节 圣诞主题 平安夜 圣诞帽 灯串 节日 装饰'
      },
      {
        id: 'window',
        title: '桌面窗口',
        rows: [
          '使用托盘图标',
          { label: '点击关闭按钮时', keywords: '关闭窗口 收起到托盘' },
          { label: '启动时窗口状态', keywords: '最大化' }
        ],
        keywords: '窗口 关闭窗口 托盘 托盘图标 菜单栏图标 启动时窗口状态 最大化 收起到托盘',
        when: ({ android }) => !android
      }
    ]
  },
  {
    id: 'mower-updates',
    path: 'updates',
    group: 'app',
    title: '更新',
    description: '管理 Mower 和游戏资源的版本。',
    keywords: '更新 软件更新 版本 正式版 公测版 自动更新 自动检查更新',
    anchors: [
      {
        id: 'software-update',
        title: 'Mower 软件更新',
        keywords: 'Mower 本体 更新渠道 本地安装包 回退 强制更新 静默重启'
      },
      {
        id: 'resource-update',
        title: '资源更新',
        keywords: '资源 资源更新 本地资源包 活动'
      }
    ]
  },
  {
    id: 'mower-data',
    path: 'data',
    group: 'app',
    title: '数据与备份',
    shortTitle: '数据',
    description: '管理档案与备份，设置数据保留期限和基报收益算法。',
    keywords: '数据 维护',
    anchors: [
      {
        id: 'profiles',
        title: '档案',
        rows: ['导入档案', '导出当前档案'],
        keywords: '档案 配置档案 选择保留内容 导入 导出 导入档案 导出档案'
      },
      {
        id: 'backup',
        title: '完整备份与恢复',
        rows: ['导出完整备份', { label: '恢复当前配置', when: ({ relay }) => !relay }],
        keywords: '完整备份 恢复 备份 恢复当前配置 ZIP',
        when: ({ extraVisible }) => extraVisible
      },
      {
        id: 'storage',
        title: '截图与报错归档',
        rows: [{ label: '截图保存时间', when: ({ android }) => !android }, '报错归档空间上限'],
        keywords: '截图 截图保存时间 报错归档 报错归档空间上限 容量 空间 磁盘',
        when: ({ extraVisible }) => extraVisible
      },
      {
        id: 'depot-history',
        title: '仓库历史',
        rows: ['读取条数', '保留条数'],
        keywords: '仓库历史 历史条数 保留条数 仓库扫描记录',
        when: ({ extraVisible }) => extraVisible
      },
      {
        id: 'income',
        title: '材料价值与基报收益',
        rows: ['材料价值', '基报收益算法', '产物价值比例'],
        keywords:
          '收益统计 材料价值 基报 基报收益算法 物品价值表 经验书价值比例 赤金价值比例 订单价值比例 回收站 一图流 Excel'
      }
    ]
  },
  {
    id: 'runtime',
    path: 'advanced',
    group: 'app',
    title: '高级',
    shortcutTitle: '高级设置',
    description: '调整截图频率和等待时间。建议保留默认值。',
    keywords: '高级参数',
    anchors: [
      {
        id: 'capture-timing',
        title: '截图与选人',
        rows: ['截图最短间隔', '选人采样间隔', '操作反馈超时'],
        keywords: '截图最短间隔 选人采样间隔 操作反馈超时 毫秒',
        when: ({ managed }) => !managed
      },
      {
        id: 'waiting',
        title: '页面等待',
        rows: ['等待场景网络自适应', '各场景的等待时间'],
        keywords: '等待场景网络自适应 等待时间 截图间隔 等待次数 网络较慢 场景等待'
      }
    ]
  }
]

export const configurationTasks = taskDefinitions.map((task) => ({
  ...task,
  kind: 'task',
  to: `${TASKS_PATH}/${task.path}`
}))

// 分组中的设置项：只写名称的项没有别名。
const anchorRows = (anchor) =>
  (anchor.rows ?? []).map((row) => (typeof row === 'string' ? { label: row } : row))
const rowsText = (anchor) =>
  anchorRows(anchor)
    .map((row) => `${row.label} ${row.keywords ?? ''}`)
    .join(' ')

// keywords 汇总分类及其全部分组和设置项，供侧栏快捷入口的搜索使用；ownKeywords 只属于分类本身。
export const settingsSections = sectionDefinitions.map((section) => ({
  ...section,
  shortTitle: section.shortTitle ?? section.title,
  kind: 'section',
  to: `${SETTINGS_PATH}/${section.path}`,
  ownKeywords: section.keywords,
  keywords: [
    section.keywords,
    ...section.anchors.map((anchor) => `${anchor.title} ${anchor.keywords} ${rowsText(anchor)}`)
  ].join(' ')
}))

const entries = [...configurationTasks, ...settingsSections]
const entriesById = new Map(entries.map((entry) => [entry.id, entry]))
const tasksByPath = new Map(configurationTasks.map((task) => [task.path, task]))
const sectionsByPath = new Map(settingsSections.map((section) => [section.path, section]))

// 已合并或改名的标识：侧栏快捷入口、旧链接和书签仍打开到它们现在所在的分类和分组。
const legacyAliases = {
  idle: { id: 'intervals', anchor: 'idle' },
  credit: { id: 'visit' },
  daily: { id: 'skland' },
  'log-display': { id: 'mower-interface', anchor: 'log' },
  window: { id: 'mower-interface', anchor: 'window' },
  assistant: { id: 'accounts', anchor: 'ai' },
  income: { id: 'mower-data', anchor: 'income' },
  'mower-profiles': { id: 'mower-data', anchor: 'profiles' }
}

function resolveId(id) {
  if (typeof id !== 'string') return null
  const alias = Object.hasOwn(legacyAliases, id) ? legacyAliases[id] : undefined
  const entry = entriesById.get(alias?.id ?? id)
  return entry ? { entry, anchor: alias?.anchor ?? '' } : null
}

export function configurationEntry(id) {
  return resolveId(id)?.entry ?? null
}

export function findTask(value) {
  const entry = configurationEntry(value)
  return entry?.kind === 'task' ? entry : (tasksByPath.get(value) ?? null)
}

export function findSection(value) {
  const entry = configurationEntry(value)
  return entry?.kind === 'section' ? entry : (sectionsByPath.get(value) ?? null)
}

// 旧版设置页的锚点：分区、旧任务编辑器和卡片 id，统一解析到新页面。
const legacyAnchors = {
  'task-devices': 'device',
  'task-runtime': 'runtime',
  'task-base': 'base',
  'task-daily': 'skland',
  'task-long': 'long',
  'task-recruit': 'recruit',
  'task-event-shop': 'event-shop',
  'task-accounts': 'accounts',
  'task-maa': 'maa',
  'task-intervals': 'intervals',
  'appearance-settings': 'mower-interface',
  'log-display-settings': 'log-display',
  'window-settings': 'window',
  'income-settings': 'income',
  'network-settings': 'network',
  'web-access-settings': { id: 'network', anchor: 'access' },
  'archive-settings': { id: 'mower-data', anchor: 'storage' },
  'settings-area-tasks': 'base',
  'settings-area-runtime': 'device',
  'settings-area-app': 'mower-interface'
}

// 位于设置分类内部、仍需滚动定位的元素 id。
const sectionAnchors = Object.fromEntries([
  ['software-update-manual', 'mower-updates'],
  ...settingsSections.flatMap((section) => section.anchors.map((anchor) => [anchor.id, section.id]))
])

export const settingsShortcutPrefix = 'settings-'

function location(resolved) {
  return resolved
    ? { path: resolved.entry.to, hash: resolved.anchor ? `#${resolved.anchor}` : '' }
    : null
}

// 把旧地址中的 #hash 解析为新位置；无法识别时返回 null，由调用方保留原地址。
export function resolveLegacyHash(hash) {
  const target = typeof hash === 'string' ? hash.replace(/^#/, '') : ''
  if (!target) return null
  if (target.startsWith(settingsShortcutPrefix)) {
    return location(resolveId(target.slice(settingsShortcutPrefix.length)))
  }
  const legacy = Object.hasOwn(legacyAnchors, target) ? legacyAnchors[target] : undefined
  const resolved =
    typeof legacy === 'object'
      ? { entry: entriesById.get(legacy.id), anchor: legacy.anchor }
      : resolveId(legacy ?? target)
  if (resolved) return location(resolved)
  if (Object.hasOwn(sectionAnchors, target)) {
    return { path: configurationEntry(sectionAnchors[target]).to, hash: `#${target}` }
  }
  return null
}

// 设置分类中某一组的地址，例如 /settings/accounts#skland-accounts。
export function settingsAnchorLocation(sectionId, anchorId) {
  const section = findSection(sectionId)
  return section ? `${section.to}${anchorId ? `#${anchorId}` : ''}` : null
}

// 条目所在的页面地址；已合并的标识带上它现在所在分组的锚点，例如 /settings/accounts#ai。
export function configurationLocation(id) {
  const target = location(resolveId(id))
  return target ? `${target.path}${target.hash}` : null
}

// 侧栏保存的快捷入口键：已合并的标识换成它现在所在分类的键，避免已保存的入口消失。
export function canonicalShortcutKey(key) {
  if (typeof key !== 'string' || !key.startsWith(settingsShortcutPrefix)) return key
  const entry = configurationEntry(key.slice(settingsShortcutPrefix.length))
  return entry ? `${settingsShortcutPrefix}${entry.id}` : key
}

// 运行环境：多开管理器启动的实例、Android 应用和远程访问页由各自的宿主接管部分设置。
export function configurationContext(config, { relay = false, updatesEnabled = null } = {}) {
  const managed = Boolean(config?.manager_owned_device)
  return {
    managed,
    android: config?.runtime_platform === 'android',
    mumuAds:
      !managed && !relay && localMumuSettings(config?.device_profile, config?.runtime_platform),
    platformKnown: Boolean(config?.runtime_platform),
    relay,
    extraVisible: !managed || config?.extra_settings_visible === true,
    updatesEnabled: updatesEnabled === true && !relay,
    webAccessEditable: config?.web_access_editable === true
  }
}

export function anchorVisible(anchor, context = {}) {
  return !anchor.when || anchor.when(context)
}

// 能否在这里检查和安装更新。“更新”中的 Mower 与资源和“MAA”中的 MAA 使用同一条件；
// 不能时说明原因，subject 是不能更新的对象。
export function updateAvailability(context, subject = 'Mower') {
  const { managed, extraVisible, updatesEnabled, relay } = context
  if (updatesEnabled && extraVisible) return { editable: true, note: '' }
  return {
    editable: false,
    note: relay
      ? '远程访问不支持检查或安装更新。请在运行 Mower 的电脑上操作。'
      : managed
        ? '此实例的更新由多开管理器统一管理。'
        : `当前运行方式不支持更新 ${subject}。`
  }
}

// 设置分类在当前环境下是否可编辑；不可编辑时仍显示分类，并说明由谁管理。
export function sectionAvailability(id, context) {
  const { managed, extraVisible } = context
  if (id === 'device' && managed)
    return { editable: false, note: '此实例由多开管理器启动，设备连接在管理器中设置。' }
  if (id === 'runtime' && managed)
    return {
      editable: true,
      note: '多开管理器统一设置截图与等待参数。本实例可单独设置等待场景网络自适应。'
    }
  if (id === 'mower-updates') {
    const updates = updateAvailability(context)
    if (!updates.editable) return updates
  }
  if (id === 'network' && !extraVisible && !context.webAccessEditable)
    return { editable: false, note: '网络与访问设置由多开管理器统一管理。' }
  return { editable: true, note: '' }
}

const groupTitle = (groups, id) => groups.find((group) => group.id === id)?.title ?? ''

// 目录文字固定，首次搜索时整理一次。可见性取决于当前实例和访问方式，每次查询时判断。
let searchIndex
function buildSearchIndex() {
  const tasks = configurationTasks.map((task) => ({
    task,
    text: settingsSearchText(task.title, task.description, task.keywords)
  }))
  const sections = settingsSections.map((section) => ({
    section,
    text: settingsSearchText(section.title, section.description, section.ownKeywords),
    anchors: section.anchors.map((anchor) => ({
      anchor,
      title: settingsSearchText(anchor.title),
      text: settingsSearchText(anchor.title, anchor.keywords, rowsText(anchor), section.title)
    }))
  }))
  return { tasks, sections }
}

// 只有命中分组且需要查找具体设置项时，才整理这个分组的行。
function indexedRows(entry) {
  entry.rows ??= anchorRows(entry.anchor).map((row) => ({
    row,
    text: settingsSearchText(row.label, row.keywords)
  }))
  return entry.rows
}

// 跨两个页面搜索：任务、设置分类和分类中的分组都参与。分类按自己的名称、说明和关键词匹配，
// 分组单独匹配并跟在所属分类之后；当前运行环境中没有的分组不出现。结果标明所在位置，选择后直接打开。
export function searchConfiguration(query, context = null) {
  if (!String(query ?? '').trim()) return []
  searchIndex ??= buildSearchIndex()
  const matches = createSettingsMatcher(query)
  const results = searchIndex.tasks
    .filter(({ text }) => matches(text))
    .map(({ task }) => ({
      id: task.id,
      icon: task.id,
      kind: 'task',
      title: task.title,
      to: task.to,
      place: `任务配置 · ${groupTitle(taskGroups, task.group)}`
    }))
  for (const { section, text, anchors } of searchIndex.sections) {
    if (matches(text)) {
      results.push({
        id: section.id,
        icon: section.id,
        kind: 'section',
        title: section.title,
        to: section.to,
        place: '设置'
      })
    }
    if (context && !sectionAvailability(section.id, context).editable) continue
    for (const entry of anchors) {
      const { anchor } = entry
      if ((context && !anchorVisible(anchor, context)) || !matches(entry.text)) continue
      // 查询命中分组中的设置项（名称或别名）而不是分组名称时，结果写出这些项，打开后滚到并标出
      // 那一行；查询是分组名称、或只命中分组的关键词时，结果是整个分组。
      const rows = matches(entry.title)
        ? []
        : indexedRows(entry).filter(
            ({ row, text }) => (!context || anchorVisible(row, context)) && matches(text)
          )
      if (!rows.length) {
        results.push({
          id: `${section.id}#${anchor.id}`,
          icon: section.id,
          kind: 'group',
          title: anchor.title,
          to: `${section.to}#${anchor.id}`,
          place: `设置 · ${section.title}`
        })
        continue
      }
      for (const { row } of rows) {
        results.push({
          id: `${section.id}#${anchor.id}:${row.label}`,
          icon: section.id,
          kind: 'row',
          title: row.label,
          to: `${section.to}#${anchor.id}`,
          place: `设置 · ${section.title} › ${anchor.title}`,
          focus: row.label
        })
      }
    }
  }
  return results
}

// 侧栏的设置快捷入口沿用 settings-<id> 键，指向新的页面地址。
export function configurationShortcuts() {
  return [...configurationTasks, ...settingsSections].map((entry) => ({
    id: entry.id,
    key: `${settingsShortcutPrefix}${entry.id}`,
    title: entry.shortcutTitle ?? entry.title,
    to: entry.to,
    searchKeywords: entry.keywords ?? ''
  }))
}

// 路由使用的固定地址列表；后端只为清单中的地址返回页面。
export const configurationPagePaths = [
  TASKS_PATH,
  ...configurationTasks.map((task) => task.to),
  SETTINGS_PATH,
  ...settingsSections.map((section) => section.to)
]

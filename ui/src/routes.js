import {
  SETTINGS_PATH,
  TASKS_PATH,
  configurationTasks,
  resolveLegacyHash,
  settingsSections
} from '@/configuration/catalog'

// 任务配置和设置两条路由共用一个页面：分开时按地址显示其中一页，合为一页时两个地址显示同一页。
const configurationPage = () => import('@/pages/Configuration.vue')

// 旧设置地址按 #hash 解析到新位置；无法识别时打开该地址原本对应的页面。
function legacySettings(fallback) {
  return (to) => {
    const target = resolveLegacyHash(to.hash)
    return target
      ? { path: target.path, query: to.query, hash: target.hash }
      : { path: fallback, query: to.query, hash: to.hash }
  }
}

// 仅旧版配置页入口需要解析片段，子地址上的片段直接定位到当前设置分组。
export function redirectLegacyHash(to) {
  if (!to.meta.configurationPage || to.params.entry) return
  const target = resolveLegacyHash(to.hash)
  if (target && (target.path !== to.path || target.hash !== to.hash))
    return { path: target.path, query: to.query, hash: target.hash, replace: true }
}

// 每项任务与每个设置分类都有固定地址（如 /tasks/stage-plan），便于刷新、书签和后端页面清单匹配。
// 同一页面只用一条路由记录，侧栏和底部标签在子地址下仍高亮所属页面。
function configurationRoute(path, page, name, title, items) {
  return {
    path: `${path}/:entry(${items.map((item) => item.path).join('|')})?`,
    component: page,
    meta: { title, configurationPage: name },
    name
  }
}

export const routes = [
  {
    path: '/',
    children: [
      {
        path: 'readme',
        component: () => import('@/pages/readme.vue'),
        meta: { title: '帮助' },
        name: 'readme'
      },
      {
        path: '',
        component: () => import('@/pages/Log.vue'),
        meta: { title: '日志' },
        name: 'log'
      },
      configurationRoute(
        TASKS_PATH.slice(1),
        configurationPage,
        'tasks',
        '任务配置',
        configurationTasks
      ),
      configurationRoute(
        SETTINGS_PATH.slice(1),
        configurationPage,
        'settings',
        '设置',
        settingsSections
      ),
      {
        path: 'task-settings',
        redirect: legacySettings(TASKS_PATH),
        name: 'task-settings'
      },
      {
        path: 'plan-editor',
        component: () => import('@/pages/Plan.vue'),
        meta: { title: '排班' },
        name: 'plan'
      },
      {
        path: 'rescue-plan-editor',
        component: () => import('@/pages/RescuePlan.vue'),
        meta: { title: '救急排班' },
        name: 'rescue_plan'
      },
      {
        path: 'mowersettings',
        redirect: legacySettings(SETTINGS_PATH),
        name: 'mowersettings'
      },
      {
        path: 'maasettings',
        redirect: legacySettings(TASKS_PATH),
        name: 'maasettings'
      },
      {
        path: 'doc',
        component: () => import('@/pages/Doc.vue'),
        meta: { title: '文档' },
        name: 'doc'
      },
      {
        path: 'mastery-recommendation',
        component: () => import('@/pages/MasteryRecommendation.vue'),
        meta: { title: '养成规划' },
        name: 'mastery_recommendation'
      },
      {
        path: 'BasementSkill',
        component: () => import('@/pages/BasementSkill.vue'),
        meta: { title: '基建技能' },
        name: 'BasementSkill'
      },
      {
        path: 'record',
        children: [
          {
            path: 'line',
            component: () => import('@/pages/RecordLine.vue'),
            meta: { title: '心情曲线' },
            name: 'record_line'
          },
          {
            path: 'depot',
            component: () => import('@/pages/depot.vue'),
            meta: { title: '仓库数据' },
            name: 'depot'
          },
          {
            path: 'pie',
            component: () => import('@/pages/RecordPie.vue'),
            meta: { title: '心情饼图' },
            name: 'record_pie'
          },
          {
            path: 'report',
            component: () => import('@/pages/report.vue'),
            meta: { title: '基建报告' },
            name: 'report'
          },
          {
            path: 'trading_analysis',
            redirect: (to) => ({ name: 'report', query: to.query, hash: to.hash }),
            name: 'trading_analysis'
          },
          {
            path: 'recruitment',
            component: () => import('@/pages/RecruitmentStats.vue'),
            meta: { title: '公招统计' },
            name: 'recruitment'
          },
          {
            path: 'recycling',
            component: () => import('@/pages/RecyclingStats.vue'),
            meta: { title: '回收站材料统计' },
            name: 'recycling'
          },
          {
            path: 'log-schedule',
            component: () => import('@/pages/LogSchedule.vue'),
            meta: { title: '日志调度' },
            name: 'log_schedule'
          },
          {
            path: 'skland',
            component: () => import('@/pages/SklandStats.vue'),
            meta: { title: '森空岛签到统计' },
            name: 'skland'
          }
        ]
      }
    ]
  },
  { path: '/:pathMatch(.*)', component: () => import('@/pages/NotFound.vue') }
]

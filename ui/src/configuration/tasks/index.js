// 每项任务的编辑器：任务详情外壳统一说明任务、执行节奏与前提条件，这里只提供任务自己的做法。
// 编辑器按需加载，第一次打开某项任务时才加载它的编辑器，刷理智、空闲长任务等较大的编辑器不会拖慢页面。
import { defineAsyncComponent } from 'vue'
import TaskEditorLoading from '../TaskEditorLoading.vue'

const lazy = (load) =>
  defineAsyncComponent({
    loader: load,
    loadingComponent: TaskEditorLoading,
    delay: 120,
    suspensible: false
  })

export const taskEditors = {
  runorder: lazy(() => import('./RunOrderTask.vue')),
  clue: lazy(() => import('./ClueTask.vue')),
  shop: lazy(() => import('./CreditShopTask.vue')),
  workshop: lazy(() => import('./WorkshopTask.vue')),
  training: lazy(() => import('./MasteryTask.vue')),
  base: lazy(() => import('./RescueTask.vue')),
  skland: lazy(() => import('./SklandTask.vue')),
  'event-sign-in': lazy(() => import('./EventSignInTask.vue')),
  mail: lazy(() => import('./MailTask.vue')),
  visit: lazy(() => import('./VisitTask.vue')),
  'credit-fight': lazy(() => import('./CreditFightTask.vue')),
  rewards: lazy(() => import('./RewardsTask.vue')),
  report: lazy(() => import('./ReportTask.vue')),
  'stage-plan': lazy(() => import('@/components/MaaWeekly.vue')),
  'event-shop': lazy(() => import('./EventShopTask.vue')),
  recruit: lazy(() => import('./RecruitTask.vue')),
  trust: lazy(() => import('./TrustTask.vue')),
  depot: lazy(() => import('./DepotTask.vue')),
  long: lazy(() => import('@/components/LongTasks.vue'))
}

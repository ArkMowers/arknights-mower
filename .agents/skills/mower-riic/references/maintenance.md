# 收益演算维护与验证

## 修改入口

- 前端入口：`ui/src/pages/Plan.vue` 与 `ui/src/components/PlanIncomeDialog.vue`。
- 缓存：`server.py` 的 `/riic/income-cache` 只读共享森空岛快照，`utils/building_skills.py` 筛选练度与库存字段。算法复用 `/report/recycling_settings`，演算前重新读取；切换共享算法只修改对应系数，保留其他共享估值。
- 自动校验：`server.py` 的 `/validate-plan` 接收同一次演算的排班和练度模式，使用隔离配置检查主副表组合；失败、校验未完成或请求异常均不创建 Worker。全员满练与手动练度跳过森空岛名单检查，缓存模式只检查本地数据。
- 输入与参数：`ui/src/riic/income.js`；默认预热 3 天、统计 28 天。
- 演算由 `ui/src/riic/incomeSession.js` 管理。加速路径用 `incomeWasmWorker.js` 调用 `native/riic/`，旧版走 `incomeWorker.js`。改动调度或生产规则后按[构建说明](../../../../ui/README.md#构建收益演算模块)对照两个 Worker。上次结果存储：`incomeArchive.js`；图片：`incomeImage.js`；甘特图主题适配：`ui/src/components/IncomeTimeline.vue`；图表使用固定源码中的 `components/workbench/ScheduleTimelineGantt.vue`，时间轴使用 `workbench/timeline/`。
- 固定源码：`ui/src/riic/vendor/`，`source.json` 记录来源提交、Mower 参考版本和逐文件 SHA-256。保留目录内已有许可证；来源记录不授予其他许可证。
- AI 检查材料：`ui/src/riic/incomeReview.js` 从同一成功记录提取原表、参数、工休、零心情驻岗、延期和有限事件；`PlanIncomeDialog.vue` 提供分析按钮，现有聊天附件流程暂存材料。行为边界由[AI 助手子系统说明](../../../../docs/subsystems/ai-assistant.md#income-review-draft)规定。
- 当前教程：`arknights_mower/agent/tools/riic_tutorial.py` 为 `mower_tutorial` 读取自带 HTML 的固定排班章节；知识文件只保留导读，不复制教程正文。
- 原图片接口：`server.py` 的 `/dialog/save/img`，可使用显式排班快照；导入继续走 `/import` 和 `arknights_mower/utils/qrcode.py`。

## 同步固定源码

从明确的计算器提交读取所需模块及全部相对依赖，不依赖另一份本地检出路径。比对主副表、组绑定、库存、宿舍与菲亚梅塔相关行为；记录上游与当前 Mower 调度之间的差异。计算器引用版本不等于当前本体版本。同轮普通下班规划显式保留各组已成功分配的床位；后续组的 Free 占位符不能清除这些入住预约或召回已安排休息的主班。

现有包包含计算桥接、排班转换、诊断、甘特图及相关依赖。保留所需 JSON 数据与 Mower 来源许可。同步后逐文件更新摘要，并从仓库根目录运行 `python .agents/skills/mower-riic/scripts/verify_calculator.py`；`ui/.oxfmtrc.json` 和 `ui/.oxlintrc.json` 排除固定源码，避免格式检查改写来源。不要把源码目录格式化成与来源不一致却仍保留旧摘要。生成物构建须包含 Worker 和数据，不能只测试 Vite 开发服务。新增运行依赖需要纳入前端锁文件。

结果窗口声明缓存、手填或满配练度及库存来源、初始心情、保存的设施等级及未设置时的推断值、理想跑单、读房时钟及忽略的点击耗时、理论期望或随机抽样模式、无人机目标与资源口径。理论模式按关键事件推进并忽略页面操作耗时，无人机按生成能力及当前主副表目标分段分配，不模拟无人机库存、容量、阈值和检查间隔；切产物提前使用的加速份额由后续生成能力优先结算，未结算部分不计收入，原材料约束继续生效。结果展示生成、有效分配、损耗、未利用和待结算份额，历史库存模型保留原说明且不重算。抽样模式保留原时钟及无人机库存和阈值规则；抽样共用可留空的固定种子输入，留空每次随机生成，填写则固定；单裁缝支持理论模式，概率按工作满整小时等幅递增；同站普通赤金订单实际受多名裁缝影响时，两种模式均停止演算并说明不支持，不影响未生效副表或未上班候选；订单保留获取时的分布，逐档结算特殊效果后求期望。连续期望产出、历史种子兼容及轮换与无人机边界观察遵循[理论期望收益](../../../../docs/subsystems/plan-editor.md#expected-order-income)。库存副表必须使用有限库存，日均外源材料从预热开始持续补入，采样开始不额外补货；外源补入不计收益。日均收益除以实际统计天数，预热和初始库存不得算入收入；赤金的实际收入、支出与余额放在库存明细，并在窗口展示初始、统计开始与期末余额。龙门币净值扣除采样期制造支出；潜在模式的成本事件只供报告观察，不改变账本或生产。导出图在原排班上方显示日均收益、日均产物小图标和注明演算、预热及采样天数的验证章；名称仅用于文件名。产物复用现有图片，回收站复用房间识别模板中的标志。非理智算法下，赤金按制造数量乘 500 加特殊订单溢价显示龙门币等价值，不扣交付消耗；普通交付本身不产生这项等价值。实际赤金消费与余额保留在库存明细，折算额不写入库存；龙门币产出与制造源石碎片消耗的龙门币、固源岩及装置分别显示。旧成功记录使用保存的制造与特殊溢价数据重现同一口径，加权收益不重算；无人机标记使用本次结果和原图设施位置。原材料亏空默认开启，涵盖制造与交付所需材料；关闭后按初始库存、日均外源材料和演算产出约束生产，遵循[材料输入规则](../../../../docs/subsystems/plan-editor.md#income-material-inputs)。回收站演算只统计产出次数，不生成随机材料；独立[理智算法](../../../../docs/subsystems/plan-editor.md#sanity-income)按现有产出与消耗另行估值。公招刷新按办公室实际演算区间的驻员、心情及已解锁技能统计，预热进度延续而完成次数剔除；假设及时使用次数，不模拟存满停工；旧加权算法不折算刷新收益，理智算法使用可修改的黄票期望和有效单价。图标使用办公室识别模板中的标志；来源和边界见[公招刷新产出](../../../../docs/subsystems/plan-editor.md#recruitment-refresh-production)。

甘特图直接复用固定计算器的组件与时间轴模块，保留相对路径和来源摘要。Mower 包装组件适配主题、控件间距和窄窗口布局。[本地补丁](../../../../ui/src/riic/vendor/source.json)支持把时间导航显示在图表底部，并让悬停提示在缩放后和窗口边缘保持在视口内。补丁只影响显示，保留时间轴数据。Worker 记录采样驻员区间并生成设施、干员分道。甘特图使用这些区间，独立于实测心情页，演算不另存心情曲线。横轴从采样起点计时，不包含预热。图表默认折叠、窗口为 24 小时，筛选、时间导航、事件标记及分卷导出均沿用源码。原始区间完整保留，密集切换仅在显示时合并。甘特图上方默认展开干员时间总览，从成功演算报告读取工休与零心情驻岗统计，口径见[收益图片导出](../../../../docs/subsystems/plan-editor.md#income-export)。成功记录一并保存演算报告与时间轴。缺少时间轴的旧记录仍可查看收益和导出原排班收益图，查看甘特图时提示重新演算。

## 定向验证

从 `ui/` 执行修改范围对应的文件：

```bash
npm test -- src/riic/incomeContinuous.test.js src/riic/incomeExpectation.test.js src/riic/incomeTailor.test.js src/riic/incomeStability.test.js src/riic/incomeExpectedPlan.test.js src/riic/income.test.js src/riic/incomeSession.test.js src/riic/incomeArchive.test.js src/components/PlanIncomeDialog.test.js src/components/IncomeActivity.test.js src/riic/incomeTimeline.test.js src/riic/vendor/workbench/timeline/timelineModel.spec.ts src/riic/vendor/workbench/timeline/timelineDisplay.spec.ts
```

给定图片排班的回归默认使用 24 小时采样、全员满练、潜在产出、82 权重及 B303 无人机目标；完整主副表与高级设置不变。需要比较完整周期时，从 `ui/` 执行 `MOWER_INCOME_LONG_TEST=1 npm test -- src/riic/incomeExpectedPlan.test.js`，使用 3 天预热与 28 天采样。原图没有练度与库存快照，图中旧收益不能作为新演算的固定期望值。

自动校验从仓库根目录执行 `pytest arknights_mower/tests/income_validation_tests.py arknights_mower/tests/backup_validation_tests.py arknights_mower/tests/schedule_roster_tests.py`。另用真实窗口检查 140% 与 200% 缩放、窄屏及浅深主题，确认参数页只有内容区纵向滚动且底栏可见。

图片传递从仓库根目录执行：

```bash
pytest arknights_mower/tests/config_backup_tests.py -k 'income or recycling_plan_json_and_image_round_trip'
```

AI 知识与现有表检查修改执行 `arknights_mower/tests/riic_assistant_tests.py` 和 `arknights_mower/tests/ai_prompt_contract_tests.py`，涉及真实工具注册或调用再加入 `ai_feature_tests.py`。教程测试覆盖源码与打包路径、缺失及过大文件、固定章节和摘录上限。按需要运行前端生产构建一次，确认独立 Worker 产物；不要在快速迭代中反复构建。

同轮入住预约执行 `npm test -- src/riic/incomeDormReservations.test.js src/riic/vendor/scheduler/mowerSharedGroups.spec.ts`，确认后续组规划不清除较早组的临时床位，完整普通下班规划仍将两组主班送入宿舍并保留工作替班。 普通换人前沿用本体 `departing_plan` 读取离开者心情，确认离宿后保留达标实测并停止旧恢复速度；明确回满或整组回满要求未满足时，已恢复组员让床不召回仍在休息的必需成员；个人上限离宿可单独安排本组正常回班，失败时原离宿期限继续有效。追加 `src/riic/vendor/scheduler/mowerCompletedDeparture.spec.ts`，核验期限等号、单人及合并清退、未来恢复期限和个人心情上限。

核对甘特图采样起点、设施及干员分道、窗口导航、筛选和图片导出，并用相同输入比较区间记录开启和关闭时的产出。核对完成后不自动下载、手动导出使用冻结结果，以及取消、创建失败、消息反序、页面卸载和导出失败重试；核对关闭、刷新后恢复上次成功演算，保存不将完整报告转换为单个 JSON 字符串，去除嵌套 Vue 代理后保留共享对象和图片；核对大规模共享报告、输入隔离及旧记录兼容。存储失败保留旧记录、旧窗口保存不覆盖新结果，排班变更后仍导出原快照，以及浅深主题下加高图片的完整二维码回导。用可手算场景验证数量，用代表性完整窗口验证调度和资源。测试通过不能证明真实设备收益。

无人机标记只使用成功演算保存的单个加速目标，不因切换产物等其他用机事件增加标记；选择不使用时不显示标记。标记保留原图设施位置，使用无底色的浅黄或浅蓝图标。

设施等级在排班编辑器保存为 `facility_levels`，主副表共用；无需在收益窗口再次配置。右侧会客室、加工站、办公室、训练室和回收站未设置时默认三级，空房也计入建筑耗电，显式等级优先。维护时遵循[设施等级与电量规则](../../../../docs/subsystems/plan-editor.md#saved-facility-levels)，核对自动保存、未驻员建筑耗电、主副表容量、二维码往返及采样区间中的实际心情恢复速率。宿舍按当前等级满氛围，不能用任意速率覆盖掩盖等级传递问题。


性能改动使用 `ui/src/riic/incomePerformance.test.js` 核对预演复制隔离、收益、库存和完整调度轨迹与基线一致。需要计时对照时，从 `ui/` 执行 `MOWER_INCOME_BENCHMARK=1 MOWER_INCOME_BENCHMARK_LOG=/tmp/mower-income-speed.jsonl npm test -- src/riic/incomePerformance.test.js --maxWorkers=1`；同一给定排班按基线、优化、优化、基线顺序计算 24 小时，以完整结果摘要核验等价，计时不含摘要生成。计时受主机负载影响，不作为收益正确性的替代。显式完整周期回归允许 20 分钟测试时限，生产演算的区间上限保持原设置。

理论期望时钟与原生时钟的性能对照使用 `MOWER_INCOME_TIMING_BENCHMARK=1 MOWER_INCOME_BENCHMARK_LOG=/tmp/mower-income-timing.jsonl npm test -- src/riic/incomePerformance.test.js --maxWorkers=1`，按原生、理论、理论、原生顺序计算同一完整排班的 24 小时。该对照保留连续收益口径，但理论时钟忽略页面操作并按生成能力分配无人机，抽样时钟按库存和阈值用机，因此允许收益和详细轨迹有差异；固定条件收益率由连续产出的手算场景验证。

AI 分析材料修改执行 `npm test -- src/riic/incomeReview.test.js src/components/PlanIncomeDialog.test.js src/components/ChatBot.test.js`，按实际改动选择用例。核对材料始终来自同次成功记录，当前编辑表和参数不替换原输入；失败或停止后分析旧记录要标明上次成功，旧来源字段缺失保持未知。四个附件各不超过 6000 字符，保留完整记录并报告省略数；延期和事件的时间基准包含预热，不能把缺少 `resolvedAt` 当期末死锁。验证草稿与附件保护、忙碌状态、上传失败及配置档案切换；只能填入草稿，发送仍由用户操作。工休和原因链口径沿用[AI 助手的收益诊断规则](../../../../docs/subsystems/ai-assistant.md#riic-topic-routing-and-income-estimates)，收益比较固定相同输入条件，不把目标练度当实际事实。

疑似代码异常按[AI 助手子系统说明的代码诊断与反馈规则](../../../../docs/subsystems/ai-assistant.md#riic-code-diagnosis-and-feedback)核对配置、演算模型和调度实现。检查 `code_diagnosis` 索引的路径、实际扫描行号、摘要及缺失状态，再读取源码上下文；当前源码与报告版本分开，不通过改表掩盖代码问题。模拟复现材料先形成反馈草稿，相对小时不能生成实机日期或日志引用。有实际发生时间的实机事件再使用 `inspect_feedback` 和 `evidence_windows`；发送仍需用户明确同意及接口所需实际时间和有效引用。相关提示要求使用 `ai_prompt_contract_tests.py` 的代码诊断用例验证，不声称自动修代码或已发送反馈。

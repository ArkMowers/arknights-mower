# 游戏任务与调度实现

这里包含具体游戏任务和基建调度。运行装配从 [__main__.py](../__main__.py) 进入；公共场景导航由 [SceneGraphSolver](../utils/graph.py) 提供。

| 修改对象 | 源码入口 | 规则说明或验证入口 |
| :--- | :--- | :--- |
| 排班计划、执行顺序、状态提交与恢复 | [BaseSchedulerSolver](base_schedule.py)、[调度模块](base_scheduler/) | [按操作查找源码和测试](../../docs/subsystems/base-scheduler.md#start-with-the-affected-operation)、[调度回归](../tests/base_scheduler_tests.py) |
| 基建队列、任务派发与异常处理 | [基建调度流程](base_scheduler/infra_cycle.py)、[单项任务派发](base_scheduler/infra_dispatch.py) | [失败任务让行](../tests/task_failure_retention_tests.py)、[跑单中断与恢复](../tests/run_order_window_recovery_tests.py) |
| 启动与换班时读取心情、检查驻员 | [心情读取](base_scheduler/mood_reading.py)、[驻员纠错](base_scheduler/staffing_correction.py) | [启动驻员核对](../tests/initial_staffing_reconciliation_tests.py) |
| 轮休、替班与整组交接 | [休息规划](base_scheduler/rest_planning.py)、[换班协调](base_scheduler/shift_coordination.py) | [交接前复核](../tests/coordination_commit_tests.py) |
| 跨房间换人和跑单原班恢复 | [批量换人](base_scheduler/staffing_batch.py)、[房间顺序](base_scheduler/room_route.py) | [跑单原班恢复](../tests/run_order_restoration_tests.py) |
| 干员筛选、宿舍选人和单间换人 | [干员选择](base_scheduler/operator_selection.py)、[宿舍选择](base_scheduler/dorm_selection.py)、[单间执行](base_scheduler/room_arrangement.py)、[BaseMixin](base_mixin.py) | [换人操作和验证入口](../../docs/subsystems/base-scheduler.md#start-with-the-affected-operation) |
| 加工站连续换人、配方选择和库存确认 | [加工换人](base_scheduler/workshop_batch.py)、[中断后原班核对](base_scheduler/workshop_restoration.py)、[配方与批次执行](base_scheduler/workshop_execution.py) | [连续换人](../tests/workshop_batch_tests.py)、[配置变更](../tests/workshop_inflight_tests.py)、[批次确认与专精派发](../tests/workshop_mastery_dispatch_tests.py) |
| 制造站和贸易站切换产物 | [切换规划](base_scheduler/product_planning.py)、[切换执行](base_scheduler/product_execution.py) | [切换批次回归](../tests/product_switch_batch_tests.py) |
| MAA 实例、回调和任务执行 | [实例与回调](base_scheduler/maa_session.py)、[任务参数](base_scheduler/maa_parameters.py)、[执行流程](base_scheduler/maa_execution.py) | [回调与掉落](../tests/maa_callback_tests.py)、[启动前检查](../tests/maa_large_task_start_guard_tests.py) |
| MAA 与本地作战的选关规则 | [关卡规划](base_scheduler/stage_planning.py)、[本地作战](base_scheduler/local_operation.py) | [库存选关](../tests/maa_stage_inventory_scheduler_tests.py)、[本地作战计划](../tests/local_operation_inventory_scheduler_tests.py) |
| MAA 任务进度、活动商店和刷新窗口 | [MAA 任务](base_scheduler/maa_tasks.py) | [日常进度回归](../tests/maa_daily_completion_tests.py)、[刷新窗口回归](../tests/maa_daily_refresh_tests.py) |
| 专精状态读取与支持干员操作 | [mastery.py](mastery.py)、[mastery_reader.py](mastery_reader.py)、[mastery_support_runtime.py](mastery_support_runtime.py) | [基建调度规范](../../docs/subsystems/base-scheduler.md)、[测试导航](../tests/README.md) |
| 自动作战 | [OperationSolver](operation.py) | [本地作战规范](../../docs/subsystems/local-operation.md) |
| 会客室线索、线索交流与信用商店续办 | [会客室操作](base_scheduler/clue_room.py)、[任务续办](base_scheduler/clue_flow.py) | [好友线索领取](../tests/clue_receive_tests.py)、[中断后继续购物](../tests/credit_shop_failure_progress_tests.py) |
| 双 Mower 模式的信息板信用领取 | [ClueCreditMixin](clue_credit.py)、[CreditShop](shop.py) | [领取规则](../../docs/subsystems/base-scheduler.md#information-board-credit-collection)、[信用回归](../tests/clue_credit_tests.py) |
| 板上已有编号的额外自有线索赠送 | [ClueGiftMixin](clue_gift.py) | [赠送规则](../../docs/subsystems/base-scheduler.md#duplicate-clue-gifts)、[赠送回归](../tests/clue_gift_tests.py) |
| 场景转换与页面识别 | [navigation.py](navigation.py)、[公共场景图](../utils/graph.py) | [系统架构](../../docs/architecture.md)、[测试导航](../tests/README.md) |

排班问题还需要跟到 [Operators](../utils/operators.py)、[计划模型](../utils/plan.py) 和[调度任务](../utils/scheduler_task.py)。通过所属子系统说明确认 Actual Occupancy 与 Projected Occupancy 的边界，再检查实际调用链中的状态变化。

本目录继承[后端约束](../AGENTS.md)。定向离线测试从仓库根目录运行；测试结果的范围见[测试导航](../tests/README.md)。

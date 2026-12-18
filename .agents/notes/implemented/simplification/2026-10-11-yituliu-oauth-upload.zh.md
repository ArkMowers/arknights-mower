---
title: 一图流 OAuth 上传
status: implemented
category: simplification
date: 2026-10-11
---

# 一图流 OAuth 上传

**[INV-GROWTH-05] OAuth 上传确认**：一图流同步使用 Bearer 令牌向 PAT 或 OAuth 保存接口发送固定的森空岛来源标识、已绑定的游戏 UID 和已校验的干员字段，只有整数业务码 200 且非负保存计数完整时才更新成功基线。

[Arknights Mower 养成规划子系统说明](../../../../docs/subsystems/growth-planning.md#6-authorized-progression-synchronization)定义上传接口。自动刷新与手动同步均调用 `sync_cached_operators`；`_upload` 只有一个生产调用方。现有锁、本地摘要和令牌文件服务两个入口。适配器直接替换旧版上传结构，删除昵称、区服校验和旧版拥有标记，无需并行客户端或额外认证存储。OAuth 上传内容不含昵称和区服，因此这些字段变化不再触发传输。

两个接口均要求填写 `source`。干员名单来自森空岛，因此 Mower 固定填写 `skland`，一图流据此将练度保存到 `playerInfo.akUid` 指定的游戏账号。技能字段仅表示专精阶段，与基础技能等级分别保存；不存在的技能保持零。潜能由缓存中从零开始的序号转换为一图流从一开始的等级。五类模组均显式发送，包含零值，因为服务端将省略字段重置为零。成功确认要求新增、更新和未变更计数之和等于提交干员数。业务失败和无效确认均保留成功摘要。已知业务错误使用本地提示，不回显远程文本或凭据。重定向和不确定请求自动重试保持禁用。

离线同步、刷新、设置及治理检查覆盖该契约。领域词汇不引入概念变更。

2026-10-11 验证：113 项后端定向测试与 8 项前端测试通过。Ruff、前端静态与格式检查通过。结构治理检查通过，保留两条既有历史归档测试引用警告。使用现有本地森空岛快照完成一次授权实际上传，确认更新 429 名干员，新增和未变更均为零；重复本地同步跳过传输并保留成功时间。提供的令牌没有读取权限（`80008`），因此证据来自保存确认，未进行读取回验。验证后删除隔离的临时设置；补丁不含凭据及玩家数据。

手动同步通过 `cultivate.start` 立即刷新森空岛，复用其唯一的 `sync_after_cultivate` 结果。刷新失败不上传旧缓存，刷新成功沿用本地上传校验与摘要去重。设置说明直接写明此顺序。离线测试覆盖新名单上传、刷新失败、缺少令牌和单次上传行为。

2026-10-17 对照一图流的[森空岛字段转换](https://github.com/Arknights-yituliu/frontend-v2-plus/blob/fde43e537c75a9494639a9f2388daf8826e7f1e9/src/utils/survey/skland.js)、[OAuth 适配](https://github.com/Arknights-yituliu/frontend-v2-plus/blob/fde43e537c75a9494639a9f2388daf8826e7f1e9/src/utils/survey/ucOperatorData.js)及[干员卡片](https://github.com/Arknights-yituliu/frontend-v2-plus/blob/fde43e537c75a9494639a9f2388daf8826e7f1e9/src/components/survey/OperatorBar.vue)，确认初版适配器错误解释了字段含义。OAuth 示例中的合并技能等级可以保存，但消费页面需要专精阶段与从一开始的潜能等级。保存计数只能证明服务端接受数据，不能证明页面正确解释练度。本次修复分别保留基础技能等级与专精阶段，并使下一次成功上传替换旧摘要。离线回归覆盖低基础技能等级、各专精阶段、潜能上下限、旧成功摘要替换及后续重复同步跳过；本次修复未读取个人账号数据或实际上传。

2026-11-27，一图流的 [PAT 接口](https://github.com/Arknights-yituliu/UserCenterV1/blob/9b9d463cca8dc96a653519077b742f9caf972e52/docs/pat/PAT接口文档.md)支持用个人访问令牌保存干员练度。手动和自动同步均支持新 PAT 和原有 OAuth 令牌。为使已有 OAuth 配置继续使用原接口，Mower 只将带 `tlc_pat_` 前缀的令牌发往 PAT 接口。所有无前缀令牌均直接使用 OAuth，包括 64 位十六进制令牌。实测干员只写 PAT 调用读取接口时，服务端提示缺少读取权限。写入接口通过权限检查后，因测试请求中的干员 ID 重复而拒绝保存。

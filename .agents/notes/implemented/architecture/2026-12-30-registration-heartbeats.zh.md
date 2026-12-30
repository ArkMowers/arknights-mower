---
format: decision
title: Windows 实例登记心跳
status: implemented
category: architecture
date: 2026-12-30
---

# Windows 实例登记心跳

[English](2026-12-30-registration-heartbeats.md)

## 问题

此前，即使只有观测时间发生变化，每个进程的 [RuntimeRegistration](../../../../arknights_mower/utils/update_runtime.py) 也会每秒同步并替换一次 JSON 文件。[自动更新](../../../../docs/subsystems/software-update.md#idle-only-automatic-updates)需要每个已就绪实例近期的空闲观测。

## 决策

[登记文件](../../../../docs/subsystems/software-update.md#4-registration-scan-boundary)继续持久保存进程快照。在 Windows 上，已就绪的实例、管理器和共享 OCR 进程在状态不变时通过会话内的共享映射发布观测时间。映射名称由完整的已保存记录决定，防止不同状态之间误用时间戳。扫描时先核实进程身份，再读取观测时间。其他平台沿用文件发布方式。

## 考虑过的替代方案

延长心跳间隔可能导致空闲实例无法更新。取消文件同步会削弱状态变更失败时的恢复保障。不同快照共用同一个时间戳，可能让已经忙碌的实例继续以旧的空闲状态通过检查。

## 后果

状态不变时，每次心跳读取一份小文件，在内存中更新两份时间戳。状态变化和显式发布时仍同步并替换登记文件。其他会话和旧版读取方可能只能获得较早的时间戳，导致自动安装延后。状态变更写入失败时，旧观测不会续期。

## 验证

[Windows 离线测试](../../../../arknights_mower/tests/update_runtime_tests.py)验证了连续 300 次状态不变的心跳没有替换文件，另一进程能读到最新观测。测试也覆盖了观测过期、写入中断、登记文件丢失、映射失败和关闭清理。另一次模拟时钟回放中，600 次空闲观测的文件同步次数从 600 次降至 1 次。这项统计只计算登记操作。

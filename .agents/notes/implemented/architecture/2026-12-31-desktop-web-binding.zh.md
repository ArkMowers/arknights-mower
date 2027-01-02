---
format: decision
title: 在本机控制桌面 Web UI 的监听范围
status: implemented
category: architecture
date: 2026-12-31
---

# 在本机控制桌面 Web UI 的监听范围

## 问题

此前即使用户只使用出站中转，[桌面启动器](../../../../webview_ui.py)也会在设置 Token 后监听所有 IPv4 地址。[Web 访问约定](../../../../docs/subsystems/web-access.md#1-session-boundary)允许通过中转认证的用户修改独立实例的 Token。主机使用者需要单独控制哪些地址接受连接。

## 决策

每个实例可以通过[本机地址文件](../../../../docs/subsystems/web-access.md#desktop-web-listeners)缩小监听范围。设置 Token 后，文件不存在时沿用监听所有 IPv4 地址的默认值，保留现有直连。文件留空时只监听回环地址，避免编辑时清空文件意外扩大监听范围。该文件独立于 Web UI 配置模型，也不随[备份和档案](../../../../docs/subsystems/config-backup.md#1-scope)迁移，远程修改配置和恢复备份都能保留本机限制。更新进程接管端口时沿用实际监听地址。

## 考虑过的替代方案

统一改为默认只监听回环地址会让已有用户升级后失去远程直连。把地址与 Token 一起保存会让远程配置修改解除本机限制。多开管理器继承的环境变量会给子进程相同的设置。只监听指定的局域网地址会导致本机窗口和进程探测失效。

## 后果

只使用中转的用户需要[在本机指定回环地址](../../../../README.md#桌面版的直连地址)才能关闭其他设备的直连。删除文件会恢复由 Token 决定的默认值。能写入实例目录的用户可以修改下次启动时的监听范围。网卡断开时保留回环监听可以避免进程反复重启。

## 验证

离线检查覆盖[启动与回环回退](../../../../arknights_mower/tests/desktop_lifecycle_tests.py)、[管理器启动检查](../../../../arknights_mower/tests/manager_instance_controls_tests.py)、[远程修改配置](../../../../arknights_mower/tests/standalone_web_access_tests.py)和[备份恢复](../../../../arknights_mower/tests/config_backup_tests.py)。在 Windows 上使用两个回环地址验证了认证、更新接管与端口释放，未连接外部网络。

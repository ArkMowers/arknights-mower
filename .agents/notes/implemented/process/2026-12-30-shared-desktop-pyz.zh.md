---
format: decision
title: 桌面双入口共用 Python 模块归档
status: implemented
category: process
date: 2026-12-30
---

# 桌面双入口共用 Python 模块归档

## 问题

alpha.17 的两个 Windows 可执行文件各自包含 13.37 MiB 完全相同的压缩模块。用户仍需能分别启动主程序和多开管理器，并且只复制当前可执行文件和内部目录就能[独立运行更新程序](../../../../arknights_mower/utils/software_update.py)。

## 决策

[桌面构建](../../../../build_assets.py)把两个入口的依赖合并到 `_internal/mower.pyz`，Mower 的源码仍单独提供。两个可执行文件各自保留入口脚本和引导程序需要的空 PYZ。[启动脚本](../../../../scripts/mower_archive.py)在 PyInstaller 安装模块导入器之前指定外部归档路径。

## 考虑过的替代方案

PyInstaller 的 MERGE 处理二进制和数据清单，两个模块归档仍各自保留。由一个入口转发给另一个入口会改变窗口所属的进程。把归档嵌入其中一个入口会要求独立更新程序同时复制两个入口。

## 后果

共享归档的内容发生变化时，OTA 发布工具会下发整个归档。单独提供 `server.py` 和 `webview_ui.py` 源码后，只要模块依赖关系不变，修改这两个文件就不需要重新下载全部依赖。

两个入口共用一份依赖，分别与运行目录一起复制后仍可独立运行。归档丢失会影响两个入口。传递归档路径依赖 PyInstaller 的启动顺序和私有属性。升级 PyInstaller 时，需要从[发布包](../../../../doc/release-platforms.md)中分别取出一个入口及运行目录，在缺少另一个入口的情况下验证启动。

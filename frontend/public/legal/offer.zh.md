# 怎么拿到源码（Lucia 开源版）

## Lucia 自己的源码

- 仓库：https://github.com/estherqines87-pixel/lucia-agent
- 许可：AGPL-3.0-only，全文见仓库里的 LICENSE。
- 如果你改过代码，并让别人通过网络使用，AGPL 第 13 条要求你向这些用户提供**你改过的那一版**源码。请把软件里「开源许可」页的链接换成你自己的仓库地址。

## 第三方 GPL / LGPL 组件的源码

本仓库**只发布源码，不发布编译好的程序、安装包或容器镜像**。你按说明构建时，这些组件由你的电脑直接从它们各自的官方来源下载：

| 组件 | 源码地址、版本与校验值在哪里 |
|---|---|
| FFmpeg 及它用到的编码库 | `deploy/render/sources.lock` |
| LibreDWG | `Dockerfile` 里 libredwg 那一段 |
| 系统软件包（bash、coreutils、ExifTool、LibreOffice 等） | Debian / Alpine 官方源码仓库：<https://sources.debian.org>、<https://git.alpinelinux.org> |
| Python 与前端依赖 | `deps/*.lock`、`frontend/package-lock.json` 列出的版本 |

完整的组件清单见《开源组件声明》。

## 你要把构建好的镜像或安装包发给别人时

那时发布者是你，按 GPL / LGPL 提供对应源码的义务由你来履行，例如随包附上源码，或给出至少三年有效的书面承诺。

## 找不到某个组件的源码

写信到 aiden0225richaiden@gmail.com，我们会帮你找到官方来源。

## 联系方式

- 版权人：Aiden Xinyi Li
- 邮箱：aiden0225richaiden@gmail.com

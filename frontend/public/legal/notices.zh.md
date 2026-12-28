# Lucia 开源组件声明

清单生成日期。请勿手改。

本产品包含第三方开源组件，各组件遵循其各自的许可条款；Lucia 自身源码按 AGPL-3.0-only 授权，各开源组件也不因随本产品分发而改变其许可。以 GNU GPL / LGPL 许可的组件，其完整对应源码可按《GPL 书面要约》索取。

## 一、概要

| 交付物 | 架构 | 组件总数 | 有义务的组件 | 需律师判断 |
|---|---|---|---|---|
| 主镜像（lucia-agent） | amd64/arm64 | 393 | 151 | — |
| 识别镜像（lucia-kbvision） | amd64/arm64 | 590 | 273 | — |
| 渲染容器（lucia-render·可选） | amd64/arm64 | 119 | 82 | — |
| 渲染容器 AMD 显卡版（lucia-render·可选） | amd64 | 142 | 86 | — |
| 计算环境（lucia-compute） | amd64/arm64 | 165 | 80 | — |
| 交付包附带的第三方程序 | amd64 | 52 | 21 | — |
| 桌面端与网页前端 | all | 127 | 38 | — |

非开源或附加限制的许可；🟠 = GPL 代码在我方服务进程内加载。两类都已提交律师判断，不代表结论。

## 二、有义务的组件

义务说明（按许可类别）：

- **署名类（CC BY）**：署名作者、给出许可链接、注明是否修改
- **字体许可（OFL 等）**：随字体附版权与许可；不得单独售卖字体
- **Artistic 许可**：随附许可全文；修改须注明并以原名以外的名称分发
- **弱著佐权（LGPL / MPL 等）**：随附许可全文；提供该组件的对应源码（随附或书面要约）；允许用户替换该库；不得禁止为调试此类修改而进行的逆向工程（LGPL）；修改过的 MPL 文件须公开
- **强著佐权（GPL）**：随附许可全文；提供完整对应源码（随附，或至少 3 年有效、对任何第三方的书面要约）；不得对接收者施加额外限制；修改须注明
- **专有·有条件可再分发**：按发行方许可协议的再分发条款：随附许可、不得单独分发、不得逆向（以协议原文为准）
- **高风险许可（需律师判断）**：非开源或附加限制许可，需律师判断能否随产品分发

Debian / Alpine 包按其 copyright 文件里覆盖二进制的段落中**最严**的许可归类（不区分包内具体文件），因此偏保守；我们对这些包统一提供源码（见书面要约）。

### 主镜像（lucia-agent）

| 名称 | 版本 | 许可 | 使用方式 | 说明 |
|---|---|---|---|---|
| FFmpeg（自编） | 9.0.2 | GPL-2.0-or-later | 独立进程（以命令行子进程调用，不与我方代码链接） | gpl 档；ffmpeg / ffprobe 由主服务以子进程调用（环境清洗 / seccomp 笼子·音视频转写、成片、素材识别、图片解码）；源码随镜像附在 /opt/lucia-ffmpeg/share/lucia-render/source/ |
| ExifTool BZZ.pm（DjVu 解压模块） | 13.25+dfsg-1 | GPL-1.0-or-later | 独立进程（以命令行子进程调用，不与我方代码链接） | Debian copyright 原文：此文件只有 GPL-1+（不能按 Artistic）；本产品不读 DjVu，随包原样分发（Perl 模块即源码） |
| ExifTool Geolocation.dat（GeoNames 数据） | 13.25+dfsg-1 | CC-BY-4.0 | 数据 / 字体 / 图像文件 | 地名数据来自 GeoNames（www.geonames.org），CC BY 4.0，须署名 |
| fonts-dejavu-core | 2.37-8 | bitstream-vera | 数据 / 字体 / 图像文件 | 字体文件 |
| fonts-dejavu-mono | 2.37-8 | bitstream-vera | 数据 / 字体 / 图像文件 | 字体文件 |
| libimage-exiftool-perl | 13.25+dfsg-1 | Artistic or GPL-1+ AND GPL-1+ AND CC-BY-4.0 | 独立进程（以命令行子进程调用，不与我方代码链接） | exiftool 由我方以子进程调用，读取相机厂商私有元数据（未修改） |
| libperl5.40 | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | ExifTool 的 Perl 运行环境 |
| libx264-164 | 2:0.164.3108+git31e19f9-2+b1 | GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ 等（另 4 段） | 动态链接（由所属程序在运行时加载） | 由 ffmpeg 的 libavcodec 加载（H.264 / HEVC 软件编码） |
| libx265-215 | 4.1-2 | GPL-2+ AND LGPL-2.1+ AND Expat 等（另 1 段） | 动态链接（由所属程序在运行时加载） | 由 ffmpeg 的 libavcodec 加载（H.264 / HEVC 软件编码） |
| perl | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | ExifTool 的 Perl 运行环境 |
| perl-base | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | ExifTool 的 Perl 运行环境 |
| perl-modules-5.40 | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | ExifTool 的 Perl 运行环境 |
| certifi | 2026.10.23 | MPL-2.0 | 进程内 import（Python 包在我方服务进程内加载） | — |
| enum-tools | 0.13.0 | LGPL-3.0-or-later | 进程内 import（Python 包在我方服务进程内加载） | — |
| psycopg | 3.3.4 | LGPL-3.0-only | 进程内 import（Python 包在我方服务进程内加载） | psycopg：数据库驱动，进程内 import |
| psycopg-binary | 3.3.4 | LGPL-3.0-only | 进程内 import（Python 包在我方服务进程内加载） | psycopg 二进制轮子：数据库驱动，进程内 import，自带 libpq 等 |
| pyphen | 0.17.2 | GNU General Public License v2 or later (GPLv2+) OR GNU Lesser General Public License v2 or later (LGPLv2+) OR Mozilla Public License 1.1 (MPL 1.1) | 进程内 import（Python 包在我方服务进程内加载） | — |
| tqdm | 4.67.3 | MPL-2.0 AND MIT | 进程内 import（Python 包在我方服务进程内加载） | — |
| alsa-lib ← av | so.2.0.0 | LGPL-2.1-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libasound-c7818c60.so.2.0.0） |
| FFmpeg libavcodec ← av | so.62.28.102 | LGPL-3.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libavcodec-5e6b81c2.so.62.28.102）；该 FFmpeg 构建启用了 libx264、libx265（GPL 库） |
| FFmpeg libavdevice ← av | so.62.3.102 | LGPL-2.1-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libavdevice-d91b4e17.so.62.3.102） |
| FFmpeg libavfilter ← av | so.11.14.102 | LGPL-2.1-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libavfilter-b5da520e.so.11.14.102） |
| FFmpeg libavformat ← av | so.62.12.102 | LGPL-2.1-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libavformat-4639def2.so.62.12.102） |
| FFmpeg libavutil ← av | so.60.26.102 | LGPL-3.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libavutil-5809ad29.so.60.26.102）；该 FFmpeg 构建启用了 libx264、libx265（GPL 库） |
| FFmpeg libswresample ← av | so.6.3.102 | LGPL-2.1-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libswresample-f0bc92fc.so.6.3.102） |
| FFmpeg libswscale ← av | so.9.5.102 | LGPL-2.1-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libswscale-88e9f973.so.9.5.102） |
| GCC Fortran runtime (libgfortran) ← numpy | so.5.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 numpy 的二进制轮子分发（libgfortran-83c28eba-468e71e5.so.5.0.0） |
| GCC libquadmath ← numpy [amd64] | so.0.0.0 | LGPL-2.1-or-later | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 numpy 的二进制轮子分发（libquadmath-2284e583-a9307bba.so.0.0.0） |
| GCC OpenMP runtime (libgomp) ← ctranslate2 | so.1.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 ctranslate2 的二进制轮子分发（libgomp-e985bcbb.so.1.0.0） |
| GCC OpenMP runtime (libgomp) ← rawpy | so.1.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 rawpy 的二进制轮子分发（libgomp-e985bcbb.so.1.0.0） |
| GMP ← av | so.10.5.0 | LGPL-3.0-or-later OR GPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libgmp-8c6c054f.so.10.5.0） |
| GnuTLS ← av | so.30.42.0 | LGPL-2.1-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libgnutls-71454fd1.so.30.42.0） |
| keyutils ← psycopg_binary [amd64] | so.1.5 | LGPL-2.1-or-later | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 psycopg_binary 的二进制轮子分发（libkeyutils-dfe70bd6.so.1.5） |
| keyutils ← psycopg_binary [arm64] | so.1.6 | LGPL-2.1-or-later | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 psycopg_binary 的二进制轮子分发（libkeyutils-fe6e95a9.so.1.6） |
| LAME ← av | so.0.0.0 | LGPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libmp3lame-8f9e436f.so.0.0.0） |
| libde265 ← pillow_heif | so.0.2.3 | LGPL-3.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 pillow_heif 的二进制轮子分发（libde265-91206b2b.so.0.2.3） |
| libheif ← pillow_heif | so.1.23.6 | LGPL-3.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 pillow_heif 的二进制轮子分发（libheif-e72ea93c.so.1.23.6） |
| libunistring ← av | so.5.2.1 | LGPL-3.0-or-later OR GPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libunistring-09f6121d.so.5.2.1） |
| libxcrypt ← psycopg_binary [amd64] | so.1 | LGPL-2.1-or-later | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 psycopg_binary 的二进制轮子分发（libcrypt-13f4f5d0.so.1） |
| libxcrypt ← psycopg_binary [arm64] | so.1.1.0 | LGPL-2.1-or-later | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 psycopg_binary 的二进制轮子分发（libcrypt-258f54d5.so.1.1.0） |
| Nettle ← av | so.8.11 | LGPL-3.0-or-later OR GPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libnettle-71a806b4.so.8.11） |
| Nettle (hogweed) ← av | so.6.11 | LGPL-3.0-or-later OR GPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libhogweed-006f41d4.so.6.11） |
| x264 ← av | so.165 | GPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libx264-d6533a8d.so.165） |
| x265 ← av | so.216 | GPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 av 的二进制轮子分发（libx265-f5385bb8.so.216） |
| x265 ← pillow_heif | so.217 | GPL-2.0-or-later | 独立进程内动态链接（随所属 Python 包只加载进独立的媒体解码助手进程，不进我方服务进程） | 随 Python 包 pillow_heif 的二进制轮子分发（libx265-4883ecb5.so.217） |

操作系统组件（106 个，均为发行版官方包、未修改）：

| 包名 | 版本 | 许可 |
|---|---|---|
| adduser | 3.152 | GPL-2+ |
| apt | 3.0.4 | GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段） |
| base-files | 13.8+deb13u8 | GPL-2+ AND verbatim |
| base-passwd | 3.6.7 | GPL-2 AND public-domain |
| bash | 5.2.37-2+b10 | GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like 等（另 1 段） |
| bsdutils | 1:2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| ca-certificates | 20250419+deb13u1 | GPL-2+ AND MPL-2.0 |
| coreutils | 9.7-3 | GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC |
| dash | 0.5.12-12 | BSD-3-Clause AND public-domain AND GPL-2+ |
| debian-archive-keyring | 2025.1 | GPL? |
| debianutils | 5.23.2 | GPL-2+ AND public-domain AND SMAIL-GPL |
| diffutils | 1:3.10-4 | GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 5 段） |
| dpkg | 1.22.22 | GPL-2+ AND public-domain-s-s-d |
| findutils | 4.10.0-3 | GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ 等（另 12 段） |
| gcc-14-base | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段） |
| grep [amd64] | 3.11-4 | GPL-3+ |
| grep [arm64] | 3.11-4+b1 | GPL-3+ |
| gzip | 1.13-1+deb13u1 | GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages |
| hostname | 3.25 | GPL-2 |
| init-system-helpers | 1.69~deb13u1 | BSD-3-clause AND GPL-2+ |
| libacl1 | 2.3.2-2+b1 | GPL-2+ AND LGPL-2+ |
| libapt-pkg7.0 | 3.0.4 | GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段） |
| libatomic1 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段） |
| libattr1 | 1:2.5.2-3 | GPL-2+ AND LGPL-2+ |
| libaudit-common | 1:4.0.2-2+deb13u1 | GPL-2 AND LGPL-2.1 |
| libaudit1 | 1:4.0.2-2+deb13u1 | GPL-2 AND LGPL-2.1 |
| libblkid1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| libc-bin | 2.41-12+deb13u5 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libc6 | 2.41-12+deb13u5 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libcairo2 | 1.18.4-1+b1 | MPL? AND MIT-like? |
| libcap-ng0 | 0.8.5-4+b1 | LGPL-2.1+ AND GPL-2+ |
| libcom-err2 | 1.47.2-3+b12 | GPL-2 AND LGPL-2 AND Expat 等（另 7 段） |
| libcrypt1 | 1:4.4.38-1 | LGPL? AND public-domain? |
| libdatrie1 | 0.2.13-3+b1 | LGPL-2.1+ |
| libdb5.3t64 | 5.3.28+dfsg2-9 | GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause 等（另 5 段） |
| libffi8 | 3.4.8-2 | GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ 等（另 2 段） |
| libfreetype6 | 2.13.3+dfsg-1+deb13u2 | GPL-3+ AND GPL-2+ AND FTL 等（另 10 段） |
| libfribidi0 | 1.0.16-1 | LGPL-2.1+ |
| libgcc-s1 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段） |
| libgdbm-compat4t64 | 1.24-2 | GPL-3+ |
| libgdbm6t64 | 1.24-2 | GPL-3+ |
| libglib2.0-0t64 | 2.84.4-3~deb13u5 | GPL-2+ AND LGPL-2.1+ AND LGPL-2+ 等（另 11 段） |
| libgmp10 | 2:6.3.0+dfsg-3 | GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception |
| libgnutls30t64 | 3.8.9-3+deb13u4 | GPL? AND LGPL? AND Apache-2.0? 等（另 4 段） |
| libgomp1 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段） |
| libgraphite2-3 | -2+deb13u1 | LGPL-2.1+ or MPL-1.1 or GPL-2+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or MPL-1.1 等（另 1 段） |
| libgssapi-krb5-2 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? 等（另 1 段） |
| libharfbuzz0b | 10.2.0-1+deb13u1 | OFL-1.1 AND MIT AND Unicode 等（另 2 段） |
| libhogweed6t64 | 3.10.1-1 | GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段） |
| libidn2-0 | 2.3.8-2 | GPL-3+ AND LGPL-3+ or GPL-2+ AND Unicode |
| libjbig0 | 2.1-6.1+b2 | GPL-2+ |
| libk5crypto3 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? 等（另 1 段） |
| libkeyutils1 | 1.6.3-6 | GPL-2+ AND LGPL-2+ |
| libkrb5-3 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? 等（另 1 段） |
| libkrb5support0 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? 等（另 1 段） |
| liblastlog2-2 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| liblcms2-2 | 2.16-2+deb13u2 | MIT AND GPL-3 AND IJG |
| libldap2 | 2.6.10+dfsg-1 | GPL-2+ AND OpenLDAP-2.8 AND OpenLDAP-2.8 and UMich and F5 等（另 13 段） |
| liblz4-1 | 1.10.0-4 | GPL-2+ AND BSD-2-clause |
| liblzma5 | 5.8.1-1+deb13u2 | GPL-2+ AND LGPL-2.1+ AND 0BSD 等（另 5 段） |
| libmount1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| libmp3lame0 | 3.100-6+b3 | GPL-1+ AND LGPL-2+ AND LGPL-2.1+ 等（另 2 段） |
| libnettle8t64 | 3.10.1-1 | GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段） |
| libnuma1 | 2.0.19-1 | LGPL? AND GPL? |
| libp11-kit0 | 0.25.5-3 | GPL-2+ with Autoconf-data exception AND BSD-3-clause AND FSFULLR 等（另 4 段） |
| libpam-modules | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段） |
| libpam-modules-bin | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段） |
| libpam-runtime | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段） |
| libpam0g | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段） |
| libpango-1.0-0 | 1.56.3-1 | LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段） |
| libpangocairo-1.0-0 | 1.56.3-1 | LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段） |
| libpangoft2-1.0-0 | 1.56.3-1 | LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段） |
| libreadline8t64 | 8.2-6 | GPL-3+ AND ISC-no-attribution |
| librtmp1 | 2.4+20151223.gitfa8646d.1-2+b5 | LGPL? AND GPL? |
| libseccomp2 | 2.6.0-2 | LGPL-2.1 |
| libselinux1 | 3.8.1-1 | public-domain AND GPL-2 |
| libsemanage-common | 3.8.1-1 | LGPL-2.1+ |
| libsemanage2 | 3.8.1-1 | LGPL-2.1+ |
| libsepol2 | 3.8.1-1 | LGPL-2.1+ |
| libsmartcols1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| libsoxr0 | 0.1.3-4+b2 | LGPL-2.1+ AND permissive1 AND permissive2 等（另 1 段） |
| libssl3t64 | 3.5.9-1~deb13u1 | Apache-2.0 AND Artistic or GPL-1+ |
| libstdc++6 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段） |
| libsvtav1enc2 | 2.3.0+dfsg-1 | LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause 等（另 3 段） |
| libsystemd0 | 257.13-1~deb13u1 | GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段） |
| libtasn1-6 | 4.20.0-2+deb13u1 | LGPL? AND GPL? |
| libthai-data | 0.1.29-2 | LGPL-2.1+ |
| libthai0 | 0.1.29-2+b1 | LGPL-2.1+ |
| libudev1 | 257.13-1~deb13u1 | GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段） |
| libunistring5 | 1.3-2 | GPL-3+ AND LGPL-3+ AND LGPL-2+ 等（另 4 段） |
| libuuid1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| libxxhash0 | 0.8.3-2 | BSD-2-clause AND GPL-2+ |
| login | 1:4.16.0-2+really2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| login.defs | 1:4.17.4-2 | BSD-3-clause AND GPL-2+ |
| mawk | 1.3.4.20250131-1 | GPL-2.0-only AND CC-BY-3.0 |
| mount | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |
| netbase | 6.5 | GPL-2 |
| openssl | 3.5.9-1~deb13u1 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.9-1~deb13u1 | Apache-2.0 AND Artistic or GPL-1+ |
| passwd | 1:4.17.4-2 | BSD-3-clause AND GPL-2+ |
| readline-common | 8.2-6 | GPL-3+ AND ISC-no-attribution |
| sed | 4.9-2+deb13u1 | GPL-3+ AND GPL-3+ and ISC |
| sqv | -3+b2 | LGPL-2.0-or-later |
| sysvinit-utils | 3.14-4 | GPL-2.0+ AND GPL-3.0 AND GPL-2.0 |
| tar | 1.35+dfsg-3.1 | GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+ |
| util-linux | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段） |

### 识别镜像（lucia-kbvision）

| 名称 | 版本 | 许可 | 使用方式 | 说明 |
|---|---|---|---|---|
| GNU LibreDWG（dwg2dxf·自编） | 0.14 | GPL-3.0-or-later | 独立进程（以命令行子进程调用，不与我方代码链接） | DWG 图纸转 DXF：dwg2dxf 在识别隔离容器里以一次性子进程调用（限时限内存·未修改上游源码）；源码随镜像附在 /opt/libredwg/share/source/ |
| Chromium headless shell（Playwright） | 148.0.7778.96 | BSD-3-Clause AND LGPL-2.1-or-later | 独立进程（以命令行子进程调用，不与我方代码链接） | 网页/动画简历离线渲染，在识别隔离容器里以独立进程运行；Chromium 本体 BSD-3-Clause，内含 LGPL 等第三方组件 |
| Playwright FFmpeg 构建 | r1011 | LGPL-2.1-or-later | 独立进程（以命令行子进程调用，不与我方代码链接） | Playwright 自带（录屏用，本产品不调用）；随附 COPYING.LGPLv2.1 |
| fonts-freefont-ttf | 20211204+svn4273-2 | GPL-3+ AND GPL-3+ with Special Font Exception | 数据 / 字体 / 图像文件 | 字体文件 |
| fonts-ipafont-gothic | 00303-23 | IPA-1 | 数据 / 字体 / 图像文件 | 字体文件 |
| fonts-liberation | 1:2.1.5-3 | SIL-OFL-1.1 | 数据 / 字体 / 图像文件 | 字体文件 |
| fonts-opensymbol | 4:102.12+LibO25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 数据 / 字体 / 图像文件 | 字体文件 |
| fonts-tlwg-loma-otf | 1:0.7.3-1 | GPL-2+ AND GPL-2+ with Font exception AND LPPL 等（另 1 段） | 数据 / 字体 / 图像文件 | 字体文件 |
| fonts-unifont | 1:15.1.01-1 | GPL-2+ | 数据 / 字体 / 图像文件 | 字体文件 |
| fonts-wqy-zenhei | 0.9.45-8 | GPL? | 数据 / 字体 / 图像文件 | 字体文件 |
| libreoffice-base-core | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-calc-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-common | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-core-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-draw-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-impress-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-style-colibre | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-uiconfig-calc | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-uiconfig-common | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-uiconfig-draw | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-uiconfig-impress | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| libreoffice-writer-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） | 独立进程（以命令行子进程调用，不与我方代码链接） | soffice 在识别隔离容器里以子进程调用（老格式文档转换） |
| cuda-bindings [amd64] | 12.9.4 | LicenseRef-NVIDIA-SOFTWARE-LICENSE | 进程内 import（Python 包在我方服务进程内加载） | — |
| nvidia-cublas-cu12 [amd64] | 12.8.4.1 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cuda-cupti-cu12 [amd64] | 12.8.90 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cuda-nvrtc-cu12 [amd64] | 12.8.93 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cuda-runtime-cu12 [amd64] | 12.8.90 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cudnn-cu12 [amd64] | 9.10.2.21 | LicenseRef-NVIDIA-Proprietary | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cufft-cu12 [amd64] | 11.3.3.83 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cufile-cu12 [amd64] | 1.13.1.3 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-curand-cu12 [amd64] | 10.3.9.90 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cusolver-cu12 [amd64] | 11.7.3.90 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cusparse-cu12 [amd64] | 12.5.8.93 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-cusparselt-cu12 [amd64] | 0.7.1 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-nvjitlink-cu12 [amd64] | 12.8.93 | NVIDIA Proprietary Software | 动态链接（由所属程序在运行时加载） | — |
| nvidia-nvshmem-cu12 [amd64] | 3.4.5 | LicenseRef-NVIDIA-Proprietary | 动态链接（由所属程序在运行时加载） | — |
| alsa-lib ← sherpa_onnx | so.2.0.0 | LGPL-2.1-or-later | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 sherpa_onnx 的二进制轮子分发（libasound-fb5348bf.so.2.0.0） |
| GCC OpenMP runtime (libgomp) ← torch | so.1 | GPL-3.0-or-later WITH GCC-exception-3.1 | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 torch 的二进制轮子分发（libgomp.so.1） |

操作系统组件（98 个，均为发行版官方包、未修改）：

| 包名 | 版本 | 许可 |
|---|---|---|
| at-spi2-common | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段） |
| coinor-libcbc3.1 | 2.10.12+ds-1 | EPL-2.0 AND LUCENT |
| coinor-libcgl1 | 0.60.9+ds-1 | EPL-2.0 |
| coinor-libclp1 | 1.17.10+ds-1 | EPL-2.0 AND Expat-CMU~warranty |
| coinor-libcoinmp0 | 1.8.4+dfsg-2 | CPL-1 AND EPL-1 |
| coinor-libcoinutils3v5 | 2.11.11+ds-5 | EPL-1 |
| coinor-libosi1v5 | 0.108.10+ds-2 | EPL-2.0 |
| dirmngr | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段） |
| gnupg | 2.4.7-21+deb13u1 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段） |
| gnupg-l10n | 2.4.7-21+deb13u1 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段） |
| gpg | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段） |
| gpg-agent | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段） |
| gpgconf | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段） |
| gpgsm | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段） |
| libabw-0.1-1 | 0.1.3-1+b2 | MPL-2.0 AND MPL-1.1 \| GPL-3 \| LGPL-3 |
| libasound2-data | 1.2.14-1+deb13u1 | LGPL-2.1+ |
| libasound2t64 | 1.2.14-1+deb13u1 | LGPL-2.1+ |
| libassuan9 | 3.0.2-2 | LGPL-2.1+ AND LGPL-2.1 AND FSFULLR 等（另 1 段） |
| libatk-bridge2.0-0t64 | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段） |
| libatk1.0-0t64 | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段） |
| libatspi2.0-0t64 | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段） |
| libavahi-client3 | 0.8-16 | LGPL? AND GPL? AND BSD? |
| libavahi-common-data | 0.8-16 | LGPL? AND GPL? AND BSD? |
| libavahi-common3 | 0.8-16 | LGPL? AND GPL? AND BSD? |
| libcdr-0.1-1 | 0.1.7-1+b3 | MPL-2.0 |
| libclucene-contribs1t64 | 2.3.3.4+dfsg-1.2+b1 | LGPL? AND Apache-2.0? |
| libclucene-core1t64 | 2.3.3.4+dfsg-1.2+b1 | LGPL? AND Apache-2.0? |
| libcmis-0.6-6t64 [amd64] | 0.6.2-2.1+b1 | MPL \| GPL2+ \| LGPL2+ |
| libcmis-0.6-6t64 [arm64] | 0.6.2-2.1+b2 | MPL \| GPL2+ \| LGPL2+ |
| libcolamd3 | 1:7.10.1+dfsg-1 | GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 等（另 8 段） |
| libcups2t64 | 2.4.10-3+deb13u2 | Apache-2.0-with-GPL2-LGPL2-Exception AND Zlib AND Apache-2.0-with-GPL2-LGPL2-Exception or BSD-2-clause |
| libdbus-1-3 | 1.16.2-2 | GPL-2+ AND LGPL-2.1+ AND GPL-2+ or AFL-2.1, and Expat and Tcl-BSDish 等（另 3 段） |
| libdconf1 | 0.40.0-5 | LGPL-2+ |
| libe-book-0.1-1 | 0.1.3-2+b4 | MPL-2.0 |
| libelf1t64 | 0.192-4 | GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ 等（另 2 段） |
| libeot0 | 0.01-5+b2 | MPL-2.0 AND other |
| libepubgen-0.1-1 | 0.1.1-1+b2 | MPL-2.0 |
| libetonyek-0.1-1 | 0.1.12-1 | MPL 2.0 |
| libfreehand-0.1-1 [amd64] | 0.1.2-3 | MPL-2.0 AND MPL-1.1 \| GPL-3+ \| LGPL-3+ |
| libfreehand-0.1-1 [arm64] | 0.1.2-3+b1 | MPL-2.0 AND MPL-1.1 \| GPL-3+ \| LGPL-3+ |
| libgbm1 | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT 等（另 8 段） |
| libgcrypt20 | 1.11.0-7+deb13u1 | GPL? AND LGPL? AND MIT? 等（另 2 段） |
| libgfortran5 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段） |
| libgl1-mesa-dri | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT 等（另 8 段） |
| libglx-mesa0 | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT 等（另 8 段） |
| libgpg-error0 | 1.51-4 | LGPL-2.1+ AND LGPL-2.1+ or BSD-3-clause AND g10-permissive |
| libgpgme11t64 | 1.24.2-3+deb13u1 | GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 2 段） |
| libgpgmepp6t64 | 1.24.2-3+deb13u1 | GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 2 段） |
| libharfbuzz-icu0 | 10.2.0-1+deb13u1 | OFL-1.1 AND MIT AND Unicode 等（另 2 段） |
| libhunspell-1.7-0 | 1.7.2+really1.7.2-10+b4 | MPL? |
| libhyphen0 | 2.8.8-7+b2 | GPL-2+ or LGPL-2.1+ or MPL-1.1+ |
| libksba8 | 1.6.7-2+b1 | LGPL? AND GPL? |
| liblangtag-common | 0.6.7-1 | LGPL \| MPL |
| liblangtag1 | 0.6.7-1+b2 | LGPL \| MPL |
| libltdl7 | 2.5.4-4 | GPL-2+ |
| libmhash2 | 0.9.9.9-10 | LGPL? |
| libmspub-0.1-1 | 0.1.4-3+b5 | MPL-2.0 |
| libmwaw-0.3-3 | 0.3.22-1+b2 | MPL2.0 \| LGPL-2+ AND BSD |
| libnpth0t64 | 1.8-3 | LGPL-2.1+ |
| libnspr4 | 2:4.36-1 | MPL-2.0 |
| libnss3 | 2:3.110-1+deb13u5 | MPL-2.0 AND Zlib AND BSD-3 等（另 1 段） |
| libodfgen-0.1-1 | 0.1.8-2+b2 | MPL-2.0 \| LGPL-2+ |
| liborcus-0.18-0 | 0.19.2-6+b1 | GPL-2 or GPL-3 AND MPL-2.0 AND MIT 等（另 1 段） |
| liborcus-parser-0.18-0 | 0.19.2-6+b1 | GPL-2 or GPL-3 AND MPL-2.0 AND MIT 等（另 1 段） |
| libpagemaker-0.0-0 | 0.0.4-1+b2 | MPL-2.0 |
| libpoppler147 | 25.03.0-5+deb13u4 | GPL-2 or GPL-3 |
| libproc2-0 | 2:4.0.4-9 | LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+ |
| libqxp-0.0-0 [amd64] | 0.0.2-1+b4 | MPL-2.0 |
| libqxp-0.0-0 [arm64] | 0.0.2-1+b5 | MPL-2.0 |
| libraptor2-0 | 2.0.16-6 | GPL-3+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or Apache-2.0 等（另 1 段） |
| librdf0t64 | 1.0.17-4+b1 | LGPL? AND Apache-2.0? |
| librevenge-0.0-0 | 0.0.5-3+b2 | MPL-2.0 AND MPL-1.1 \| GPL-3+ \| LGPL-3+ |
| libsensors-config | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段） |
| libsensors5 | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段） |
| libstaroffice-0.0-0 | 0.0.7-1+b2 | MPL2.0 \| LGPL-2+ AND BSD |
| libsuitesparseconfig7 | 1:7.10.1+dfsg-1 | GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 等（另 8 段） |
| libtext-charwidth-perl | 0.04-11+b4 | Artistic or GPL-1+ |
| libtext-wrapi18n-perl | 0.06-10 | Artistic or GPL-1+ |
| libuno-cppu3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） |
| libuno-cppuhelpergcc3-3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） |
| libuno-purpenvhelpergcc3-3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） |
| libuno-sal3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） |
| libuno-salhelpergcc3-3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） |
| libvisio-0.1-1 | 0.1.7-1+deb13u1 | MPL-2.0 |
| libwpd-0.10-10 | 0.10.3-2+b2 | GPL? AND LGPL? AND MPL? 等（另 1 段） |
| libwpg-0.3-3 | 0.3.4-3+b2 | GPL? AND MPL? AND BSD? |
| libwps-0.4-4 | 0.4.14-2+b2 | MPL-2.0 or LGPL-2.1+ |
| libzmf-0.0-0 | 0.0.2-1+b9 | MPL-2.0 |
| libzxcvbn0 | 2.5+dfsg-2+b2 | CC-BY-SA-3.0 AND Expat AND BSD-3-clause or Expat 等（另 1 段） |
| mesa-libgallium | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT 等（另 8 段） |
| pinentry-curses | -2 | GPL-2+ AND GPL-2 AND LGPL-3+ or GPL-2+ |
| procps | 2:4.0.4-9 | LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+ |
| sensible-utils | 0.0.25 | GPL-2+ AND All-permissive |
| ucf | 3.0052 | GPL-2 |
| uno-libs-private | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） |
| ure | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段） |
| x11-common | 1:7.7+24+deb13u1 | GPL? AND MIT? |
| xfonts-scalable | 1:1.0.3-1.3 | Bitstream-font? |

另有 137 个有义务的组件与主镜像同名同版本，见上文主镜像一节。

### 渲染容器（lucia-render·可选）

操作系统组件（6 个，均为发行版官方包、未修改）：

| 包名 | 版本 | 许可 |
|---|---|---|
| base-files | 13.8+deb13u7 | GPL-2+ AND verbatim |
| libc-bin | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libc6 | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libssl3t64 | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |

另有 76 个有义务的组件与主镜像同名同版本，见上文主镜像一节。

### 渲染容器 AMD 显卡版（lucia-render·可选）

| 名称 | 版本 | 许可 | 使用方式 | 说明 |
|---|---|---|---|---|
| mesa-va-drivers | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT 等（另 8 段） | 动态链接（由所属程序在运行时加载） | VA-API 硬件编解码驱动，由 FFmpeg 加载 |

操作系统组件（10 个，均为发行版官方包、未修改）：

| 包名 | 版本 | 许可 |
|---|---|---|
| base-files | 13.8+deb13u7 | GPL-2+ AND verbatim |
| libc-bin | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libc6 | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libelf1t64 | 0.192-4 | GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ 等（另 2 段） |
| libsensors-config | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段） |
| libsensors5 | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段） |
| libssl3t64 | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| mesa-libgallium | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT 等（另 8 段） |
| openssl | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |

另有 75 个有义务的组件与主镜像同名同版本，见上文主镜像一节。

### 计算环境（lucia-compute）

| 名称 | 版本 | 许可 | 使用方式 | 说明 |
|---|---|---|---|---|
| GNU LibreDWG（dwg2dxf·自编） | 0.14 | GPL-3.0-or-later | 独立进程（以命令行子进程调用，不与我方代码链接） | DWG 图纸转 DXF：dwg2dxf 在计算隔离容器里以一次性子进程调用（限时限内存·未修改上游源码）；源码随镜像附在 /opt/libredwg/share/source/ |
| GCC Fortran runtime (libgfortran) ← scipy [amd64/amd64/arm64/arm64] | so.5.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 scipy 的二进制轮子分发（libgfortran-040039e1-0352e75f.so.5.0.0） |
| GCC libquadmath ← scipy | so.0.0.0 | LGPL-2.1-or-later | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 scipy 的二进制轮子分发（libquadmath-2284e583.so.0.0.0） |
| GCC OpenMP runtime (libgomp) ← scikit_learn | so.1.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | 进程内动态链接（随 Python 包加载进我方服务进程） | 随 Python 包 scikit_learn 的二进制轮子分发（libgomp-e985bcbb.so.1.0.0） |
| DejaVu Sans | — | Bitstream-Vera AND public-domain | 数据 / 字体 / 图像文件 | 拉丁字体（字幕）·许可见 /usr/share/doc/fonts-dejavu-core/copyright |

操作系统组件（6 个，均为发行版官方包、未修改）：

| 包名 | 版本 | 许可 |
|---|---|---|
| base-files | 13.8+deb13u7 | GPL-2+ AND verbatim |
| libc-bin | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libc6 | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段） |
| libssl3t64 | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |

另有 69 个有义务的组件与主镜像同名同版本，见上文主镜像一节。

### 交付包附带的第三方程序

操作系统组件（21 个，均为发行版官方包、未修改）：

| 包名 | 版本 | 许可 |
|---|---|---|
| alpine-baselayout | 3.7.2-r1 | GPL-2.0-only |
| alpine-baselayout-data | 3.7.2-r1 | GPL-2.0-only |
| apk-tools | 3.0.9-r0 | GPL-2.0-only |
| bash | 5.3.9-r1 | GPL-3.0-or-later |
| busybox | 1.37.0-r31 | GPL-2.0-only |
| busybox-binsh | 1.37.0-r31 | GPL-2.0-only |
| ca-certificates-bundle | 20261020-r0 | MPL-2.0 AND MIT |
| gdbm | 1.26-r0 | GPL-3.0-or-later |
| keyutils-libs | 1.6.3-r4 | GPL-2.0-or-later AND LGPL-2.0-or-later |
| libapk | 3.0.9-r0 | GPL-2.0-only |
| libcap-ng | 0.8.5-r2 | GPL-2.0-or-later AND LGPL-2.1-or-later |
| libcom_err | 1.47.4-r0 | GPL-2.0-or-later AND LGPL-2.0-or-later AND BSD-3-Clause 等（另 1 段） |
| libgcc | 15.2.0-r5 | GPL-2.0-or-later AND LGPL-2.1-or-later |
| libstdc++ | 15.2.0-r5 | GPL-2.0-or-later AND LGPL-2.1-or-later |
| lz4-libs | 1.10.0-r1 | BSD-2-Clause AND GPL-2.0-or-later |
| musl-utils | 1.2.6-r3 | MIT AND BSD-2-Clause AND GPL-2.0-or-later |
| readline | 8.3.3-r1 | GPL-3.0-or-later |
| scanelf | -r1 | GPL-2.0-only |
| setpriv | 2.42.3-r1 | GPL-2.0-or-later |
| ssl_client | 1.37.0-r31 | GPL-2.0-only |
| xz-libs | 5.8.4-r0 | GPL-2.0-or-later AND LGPL-2.1-or-later AND 0BSD 等（另 1 段） |

### 桌面端与网页前端

| 名称 | 版本 | 许可 | 使用方式 | 说明 |
|---|---|---|---|---|
| Chromium（Electron 内置） | 152.0.7977.169 | BSD-3-Clause AND LGPL-2.1-or-later | 应用运行时（我方界面运行在其中） | 第三方组件许可全文随安装包 LICENSES.chromium.html |
| AXE-CORE Accessibility Audit | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Braille Translation Library | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| CF | 152.0.7977.169 | APSL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Checker Qual | 152.0.7977.169 | GPL-2.0 WITH Classpath-exception-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Darwin | 152.0.7977.169 | APSL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Darwin configd | 152.0.7977.169 | APSL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Eigen | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| ffmpeg | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| glibc | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| gtk | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| hunspell | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| ISimpleDOM COM interfaces for accessibility | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| libbrlapi | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| libsecret | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| libusbx | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Mozilla Personal Security Manager | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Mozilla Windows Cert code | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Netscape Portable Runtime (NSPR) | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| plasma-wayland-protocols | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| Speech Dispatcher | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia-bundle-flac | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia-bundle-mp3 | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia-codec-pcm | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia-codec-vorbis | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia-common | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia-core | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| symphonia-metadata | 152.0.7977.169 | MPL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| url_parse | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| v4l-utils | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| WebKit | 152.0.7977.169 | LGPL | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| xnu | 152.0.7977.169 | APSL-2.0 | 应用运行时（我方界面运行在其中） | Chromium 第三方组件 |
| @fontsource/fraunces | 5.2.9 | OFL-1.1 | 数据 / 字体 / 图像文件 | — |
| @fontsource/hanken-grotesk | 5.2.8 | OFL-1.1 | 数据 / 字体 / 图像文件 | — |
| @fontsource/ibm-plex-mono | 5.2.7 | OFL-1.1 | 数据 / 字体 / 图像文件 | — |
| @fontsource/inter | 5.3.0 | OFL-1.1 | 数据 / 字体 / 图像文件 | — |
| Noto Animated Emoji | — | CC-BY-4.0 | 数据 / 字体 / 图像文件 | 内置动态头像表情 18 个，© Google LLC，缩放至 160px 并重新编码为 WebP |

## 三、全部组件清单

下面按交付物列出全部第三方组件（含宽松许可）。Debian / Alpine 包的许可全文在镜像内 `/usr/share/doc/<包名>/copyright`，Python 包的许可全文在镜像内各自的 `*.dist-info/` 目录，前端依赖的许可随各 npm 包。

### 主镜像（lucia-agent）

**自编组件（4）**

FFmpeg（自编） 9.0.2 (GPL-2.0-or-later); minizip-ng 4.2.2 (Zlib); nv-codec-headers 13.0.19.1 (MIT); OpenColorIO 2.6.0 (BSD-3-Clause)

**自带程序（1）**

Node.js（Playwright 驱动） 24.15.0 (MIT)

**单独许可的文件（2）**

ExifTool BZZ.pm（DjVu 解压模块） 13.25+dfsg-1 (GPL-1.0-or-later); ExifTool Geolocation.dat（GeoNames 数据） 13.25+dfsg-1 (CC-BY-4.0)

**Debian 包（194）**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); base-files 13.8+deb13u8 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like 等（另 1 段）); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); curl 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause 等（另 1 段）); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 5 段）); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ 等（另 12 段）); fontconfig 2.15.0-2.3 (MIT-like?); fontconfig-config 2.15.0-2.3 (MIT-like?); fonts-dejavu-core 2.37-8 (bitstream-vera); fonts-dejavu-mono 2.37-8 (bitstream-vera); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); libarchive13t64 3.7.4-4+deb13u1 (BSD-2-clause AND Apache-2.0 AND BSD-4-clause-UCB 等（另 7 段）); libatomic1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD 等（另 9 段）); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libc6 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libcairo2 1.18.4-1+b1 (MPL? AND MIT-like?); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcom-err2 1.47.2-3+b12 (GPL-2 AND LGPL-2 AND Expat 等（另 7 段）); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libcurl4t64 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause 等（另 1 段）); libdatrie1 0.2.13-3+b1 (LGPL-2.1+); libdav1d7 1.5.1-1 (BSD-2-clause AND public-domain AND ISC 等（另 1 段）); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause 等（另 5 段）); libdebconfclient0 0.280 (BSD-2-Clause); libdeflate0 1.23-2 (Expat); libdrm-common 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libexpat1 2.9.0-1~deb13u1 (MIT); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ 等（另 2 段）); libfontconfig1 2.15.0-2.3 (MIT-like?); libfreetype6 2.13.3+dfsg-1+deb13u2 (GPL-3+ AND GPL-2+ AND FTL 等（另 10 段）); libfribidi0 1.0.16-1 (LGPL-2.1+); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgdbm-compat4t64 1.24-2 (GPL-3+); libgdbm6t64 1.24-2 (GPL-3+); libgif7 5.2.2-1+deb13u1 (MIT AND ISC); libglib2.0-0t64 2.84.4-3~deb13u5 (GPL-2+ AND LGPL-2.1+ AND LGPL-2+ 等（另 11 段）); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgnutls30t64 3.8.9-3+deb13u4 (GPL? AND LGPL? AND Apache-2.0? 等（另 4 段）); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgraphite2-3 -2+deb13u1 (LGPL-2.1+ or MPL-1.1 or GPL-2+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or MPL-1.1 等（另 1 段）); libgssapi-krb5-2 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); libharfbuzz0b 10.2.0-1+deb13u1 (OFL-1.1 AND MIT AND Unicode 等（另 2 段）); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libhwy1t64 1.2.0-2+b2 (Apache-2.0); libicu76 76.1-4 (MIT); libidn2-0 2.3.8-2 (GPL-3+ AND LGPL-3+ or GPL-2+ AND Unicode); libimage-exiftool-perl 13.25+dfsg-1 (Artistic or GPL-1+ AND GPL-1+ AND CC-BY-4.0); libimath-3-1-29t64 3.1.12-1+b3 (imath); libjbig0 2.1-6.1+b2 (GPL-2+); libjpeg62-turbo 1:2.1.5-4 (BSD-BY-LC-NE AND Zlib AND BSD-3-clause 等（另 3 段）); libjxl0.11 0.11.2-0.1~deb13u3 (BSD-3-clause-Google AND ISC-License); libk5crypto3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); libkeyutils1 1.6.3-6 (GPL-2+ AND LGPL-2+); libkrb5-3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); libkrb5support0 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); libldap2 2.6.10+dfsg-1 (GPL-2+ AND OpenLDAP-2.8 AND OpenLDAP-2.8 and UMich and F5 等（另 13 段）); libleptonica6 1.84.1-4 (BSD?); liblerc4 4.0.0+ds-5 (Apache-2.0); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD 等（另 5 段）); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause 等（另 5 段）); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libmp3lame0 3.100-6+b3 (GPL-1+ AND LGPL-2+ AND LGPL-2.1+ 等（另 2 段）); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libnghttp2-14 1.64.0-1.1+deb13u2 (Expat); libnghttp3-9 1.8.0-1 (MIT); libnuma1 2.0.19-1 (LGPL? AND GPL?); libopenjp2-7 2.5.3-2.1~deb13u2 (BSD-2 AND MIT AND BSD-3 等（另 5 段）); libopus0 1.5.2-2 (BSD-3-clause AND BSD-2-clause); libp11-kit0 0.25.5-3 (GPL-2+ with Autoconf-data exception AND BSD-3-clause AND FSFULLR 等（另 4 段）); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpango-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段）); libpangocairo-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段）); libpangoft2-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段）); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause 等（另 1 段）); libperl5.40 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); libpixman-1-0 0.44.0-3 (MIT?); libpng16-16t64 1.6.48-1+deb13u6 (libpng AND expat AND GPL-2+ or BSD-like-with-advertising-clause 等（另 2 段）); libpsl5t64 0.21.2-1.1+b1 (MIT AND Chromium); libpystring0 1.1.4-2 (BSD-Modified); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); librtmp1 2.4+20151223.gitfa8646d.1-2+b5 (LGPL? AND GPL?); libsasl2-2 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC 等（另 9 段）); libsasl2-modules-db 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC 等（另 9 段）); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsepol2 3.8.1-1 (LGPL-2.1+); libsharpyuv0 1.5.0-0.1 (BSD-3-Clause); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libsoxr0 0.1.3-4+b2 (LGPL-2.1+ AND permissive1 AND permissive2 等（另 1 段）); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssh2-1t64 1.11.1-1+deb13u2 (BSD3 AND ISC); libssl3t64 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libsvtav1enc2 2.3.0+dfsg-1 (LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause 等（另 3 段）); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libtasn1-6 4.20.0-2+deb13u1 (LGPL? AND GPL?); libtesseract5 5.5.0-1+b1 (Apache-2.0 AND MIT); libthai-data 0.1.29-2 (LGPL-2.1+); libthai0 0.1.29-2+b1 (LGPL-2.1+); libtiff6 4.7.0-3+deb13u3 (Hylafax); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libunistring5 1.3-2 (GPL-3+ AND LGPL-3+ AND LGPL-2+ 等（另 4 段）); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libva-drm2 2.22.0-3 (Expat AND Expat-advertising AND other); libva2 2.22.0-3 (Expat AND Expat-advertising AND other); libvpl2 1:2.14.0-1+b1 (MIT); libvpx9 1.15.0-2.1+deb13u1 (BSD-3-Clause AND public-domain AND ISC); libwebp7 1.5.0-0.1 (BSD-3-Clause); libwebpmux3 1.5.0-0.1 (BSD-3-Clause); libx11-6 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-data 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx264-164 2:0.164.3108+git31e19f9-2+b1 (GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ 等（另 4 段）); libx265-215 4.1-2 (GPL-2+ AND LGPL-2.1+ AND Expat 等（另 1 段）); libxau6 1:1.0.11-1 (MIT-like?); libxcb-render0 1.17.0-2+b1 (MIT?); libxcb-shm0 1.17.0-2+b1 (MIT?); libxcb1 1.17.0-2+b1 (MIT?); libxdmcp6 1:1.1.5-1 (MIT-like?); libxext6 2:1.3.4-1+b3 (MIT? AND MIT-like?); libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 (MIT-1 AND ISC); libxrender1 1:0.9.12-1 (MIT-like?); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyaml-cpp0.8 0.8.0+dfsg-7 (X11); libzimg2 3.0.5+ds1-1+b2 (WTFPL-2); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); perl-modules-5.40 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tesseract-ocr 5.5.0-1+b1 (Apache-2.0 AND MIT); tesseract-ocr-chi-sim 1:4.1.0-2 (Apache-2.0); tesseract-ocr-chi-tra 1:4.1.0-2 (Apache-2.0); tesseract-ocr-deu 1:4.1.0-2 (Apache-2.0); tesseract-ocr-eng 1:4.1.0-2 (Apache-2.0); tesseract-ocr-jpn 1:4.1.0-2 (Apache-2.0); tesseract-ocr-kor 1:4.1.0-2 (Apache-2.0); tesseract-ocr-msa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-osd 1:4.1.0-2 (Apache-2.0); tesseract-ocr-spa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-tha 1:4.1.0-2 (Apache-2.0); tesseract-ocr-vie 1:4.1.0-2 (Apache-2.0); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python 包（108）**

annotated-doc 0.0.4 (MIT); annotated-types 0.7.0 (MIT License); anyio 4.14.2 (MIT); APScheduler 3.11.2 (MIT); asyncpg 0.31.0 (Apache-2.0); av 18.1.0 (BSD-3-Clause); brotli 1.2.1 (MIT); certifi 2026.10.23 (MPL-2.0); cffi 2.0.0 (MIT); charset-normalizer 3.4.7 (MIT); click 8.4.1 (BSD-3-Clause); compact-json 1.8.2 (MIT); cramjam 2.14.0 (MIT); cryptography 50.0.0 (Apache-2.0 OR BSD-3-Clause); cssselect2 0.9.0 (BSD License); ctranslate2 4.8.3 (MIT); distro 1.9.0 (Apache License, Version 2.0); docstring_parser 0.18.0 (MIT); enum-tools 0.13.0 (LGPL-3.0-or-later); et_xmlfile 2.0.0 (MIT); fastapi 0.137.1 (MIT); fastembed 0.9.1 (Apache-2.0); faster-whisper 1.1.0 (MIT); filelock 4.2.4 (MIT); flatbuffers 25.12.19 (Apache 2.0); fonttools 4.63.0 (MIT); fsspec 2026.9.0 (BSD-3-Clause); greenlet 3.5.6 (MIT AND PSF-2.0); h11 0.16.0 (MIT); hf-xet 1.7.0 (Apache-2.0); httpcore 1.0.9 (BSD-3-Clause); httptools 0.7.1 (MIT); httpx 0.28.1 (BSD-3-Clause); huggingface_hub 1.21.0 (Apache-2.0); idna 3.16 (BSD-3-Clause); importlib_resources 7.1.0 (Apache-2.0); jiter 0.15.0 (MIT); lark-oapi 1.6.5 (MIT); loguru 0.7.3 (MIT License); lxml 6.1.1 (BSD-3-Clause); markdown-it-py 4.2.0 (MIT License); mdurl 0.1.2 (MIT License); mmh3 5.3.1 (MIT License); numbers-parser 4.19.0 (MIT); numpy 2.5.4 (BSD-3-Clause AND 0BSD AND MIT 等（另 2 段）); onnxruntime 1.31.0 (MIT License); openpyxl 3.1.5 (MIT); packaging 26.2 (Apache-2.0 OR BSD-2-Clause); pillow 13.0.0 (MIT-CMU); pillow_heif 1.8.1 (BSD-3-Clause); playwright 1.60.0 (Apache-2.0); prometheus_client 0.26.0 (Apache-2.0 AND BSD-2-Clause); protobuf 7.36.2 (3-Clause BSD License); psycopg 3.3.4 (LGPL-3.0-only); psycopg-binary 3.3.4 (LGPL-3.0-only); py_rust_stemmers 0.1.8 (MIT); pycparser 3.0 (BSD-3-Clause); pycryptodome 3.23.0 (BSD, Public Domain); pydantic 2.13.4 (MIT); pydantic-settings 2.16.1 (MIT); pydantic_core 2.46.4 (MIT); pydyf 0.12.1 (BSD License); pyee 13.0.1 (MIT); Pygments 2.20.0 (BSD-2-Clause); pypdf 6.21.4 (BSD-3-Clause); pypdfium2 5.14.0 (BSD-3-Clause, Apache-2.0, dependency licenses); pyphen 0.17.2 (GNU General Public License v2 or later (GPLv2+) OR GNU Lesser General Public License v2 or later (LGPLv2+) OR Mozilla Public License 1.1 (MPL 1.1)); pytesseract 0.3.13 (Apache License 2.0); python-dateutil 2.9.0.post0 (Apache-2.0 OR BSD-3-Clause); python-docx 1.2.0 (MIT); python-dotenv 1.2.2 (BSD-3-Clause); python-multipart 0.0.32 (Apache-2.0); python-pptx 1.0.2 (MIT); python-snappy 0.7.3 (BSD); PyYAML 6.0.3 (MIT); rawpy 0.27.1 (MIT); redis 7.4.0 (MIT); reportlab 4.5.1 (BSD License); requests 2.34.2 (Apache-2.0); requests-toolbelt 1.0.0 (Apache 2.0); rich 15.0.0 (MIT); sentry-sdk 2.72.0 (MIT); setuptools 84.2.1 (MIT); shellingham 1.5.4 (ISC License); sigfig 1.4.0 (MIT); silk-python 0.2.8 (BSD); six 1.17.0 (MIT); sniffio (MIT OR Apache-2.0); starlette (BSD-3-Clause); structlog 25.5.0 (MIT OR Apache-2.0); tinycss2 1.5.1 (BSD License); tinyhtml5 2.1.0 (MIT License); tokenizers 0.23.3 (Apache Software License); tqdm 4.67.3 (MPL-2.0 AND MIT); typer 0.25.1 (MIT); typing-inspection 0.4.2 (MIT); typing_extensions 4.15.0 (PSF-2.0); tzlocal 5.3.1 (MIT); urllib3 2.8.0 (MIT); uvicorn 0.47.0 (BSD-3-Clause); uvloop 0.22.1 (MIT License); watchfiles 1.2.0 (MIT); wcwidth 0.9.3 (MIT License); weasyprint 70.0 (BSD License); webencodings 0.5.1 (BSD); websockets 15.0.1 (BSD-3-Clause); xlsxwriter 3.2.9 (BSD-2-Clause); zopfli 0.4.1 (Apache-2.0)

**Python 轮子自带的库（81）**

alsa-lib so.2.0.0 (LGPL-2.1-or-later); Brotli · libbrotlicommon so.1.2.0 (MIT); Brotli · libbrotlidec so.1.2.0 (MIT); CTranslate2 so.4.8.3 (MIT); Cyrus SASL so.3.0.0 (BSD-Attribution-HPND-disclaimer); dav1d so.7.0.0 (BSD-2-Clause); FFmpeg libavcodec so.62.28.102 (LGPL-3.0-or-later); FFmpeg libavdevice so.62.3.102 (LGPL-2.1-or-later); FFmpeg libavfilter so.11.14.102 (LGPL-2.1-or-later); FFmpeg libavformat so.62.12.102 (LGPL-2.1-or-later); FFmpeg libavutil so.60.26.102 (LGPL-3.0-or-later); FFmpeg libswresample so.6.3.102 (LGPL-2.1-or-later); FFmpeg libswscale so.9.5.102 (LGPL-2.1-or-later); FreeType so.6.20.6 (FTL OR GPL-2.0-or-later); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GMP so.10.5.0 (LGPL-3.0-or-later OR GPL-2.0-or-later); GnuTLS so.30.42.0 (LGPL-2.1-or-later); HarfBuzz so.0.61450.0 (MIT); JasPer so.7.0.0 (JasPer-2.0); Kerberos (com_err) so.2.1 (MIT); keyutils so.1.5 (LGPL-2.1-or-later); keyutils so.1.6 (LGPL-2.1-or-later); LAME so.0.0.0 (LGPL-2.0-or-later); libavif so.16.4.2 (BSD-2-Clause); libde265 so.0.2.3 (LGPL-3.0-or-later); libdrm so.2.4.0 (MIT); libheif so.1.23.6 (LGPL-3.0-or-later); libjpeg-turbo so.62.4.0 (IJG AND BSD-3-Clause AND Zlib); libjpeg-turbo so.8.3.2 (IJG AND BSD-3-Clause AND Zlib); libpng · libpng16 so.16.58.0 (Libpng-2.0); libselinux so.1 (public-domain); LibTIFF so.6.3.0 (libtiff); libunistring so.5.2.1 (LGPL-3.0-or-later OR GPL-2.0-or-later); libvpx so.12.0.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp · libwebpdemux so.2.0.17 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libXau so.6.0.0 (MIT); libXau so.6.0.0 (MIT); libxcb so.1.1.0 (MIT); libxcb so.1.1.0 (MIT); libxcb · libxcb-shape so.0.0.0 (MIT); libxcb · libxcb-shm so.0.0.0 (MIT); libxcb · libxcb-xfixes so.0.0.0 (MIT); libxcrypt so.1 (LGPL-2.1-or-later); libxcrypt so.1.1.0 (LGPL-2.1-or-later); Little CMS so.2.0.19 (MIT); Little CMS so.2.0.10 (MIT); MIT Kerberos so.3.3 (MIT); MIT Kerberos (GSSAPI) so.2.2 (MIT); MIT Kerberos (k5crypto) so.3.1 (MIT); MIT Kerberos (support) so.0.1 (MIT); Nettle so.8.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); Nettle (hogweed) so.6.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); oneVPL dispatcher so.2.16 (MIT); OpenBLAS · libscipy_openblas64_  (BSD-3-Clause); opencore-amr · libopencore-amrnb so.0.0.5 (Apache-2.0); opencore-amr · libopencore-amrwb so.0.0.5 (Apache-2.0); OpenJPEG so.2.5.4 (BSD-2-Clause); OpenLDAP (liblber) so.2.0.200 (OLDAP-2.8); OpenLDAP (libldap) so.2.0.200 (OLDAP-2.8); OpenSSL (libcrypto) so.3 (Apache-2.0); OpenSSL (libcrypto)  (Apache-2.0); OpenSSL (libssl) so.3 (Apache-2.0); Opus so.0.11.1 (BSD-3-Clause); PCRE so.1.2.0 (BSD-3-Clause); PCRE · libpcre2-8 so.0.7.1 (BSD-3-Clause); PostgreSQL client (libpq) so.5.18 (PostgreSQL); SVT-AV1 so.4.1.0 (BSD-3-Clause-Clear); x264 so.165 (GPL-2.0-or-later); x265 so.216 (GPL-2.0-or-later); x265 so.217 (GPL-2.0-or-later); XZ Utils (liblzma) so.5.8.4 (0BSD); Zstandard so.1.5.7 (BSD-3-Clause OR GPL-2.0-only)

**字体（1）**

Droid Sans Fallback  (Apache-2.0)

**模型权重（2）**

bge-small-zh BAAI/bge-small-zh-v1.5 (MIT); multilingual-e5-large intfloat/multilingual-e5-large (MIT)

另有 2 个宽松许可（MIT / Apache-2.0）的 Python 客户端库未在此逐一列名，其许可全文随包保存在镜像内各自的 `*.dist-info/` 目录。

### 识别镜像（lucia-kbvision）

**自编组件（1）**

GNU LibreDWG（dwg2dxf·自编） 0.14 (GPL-3.0-or-later)

**自带程序（6）**

Chromium headless shell（Playwright） 148.0.7778.96 (BSD-3-Clause AND LGPL-2.1-or-later); FireRedASR2S（源码） 0.0.1 (Apache-2.0); llama.cpp（CPU 版） ggml 0.26.0 (MIT); llama.cpp（NVIDIA 显卡版） ggml 0.26.0 (MIT); Node.js（Playwright 驱动） 24.15.0 (MIT); Playwright FFmpeg 构建 r1011 (LGPL-2.1-or-later)

**Debian 包（352）**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); at-spi2-common 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段）); base-files 13.8+deb13u8 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like 等（另 1 段）); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coinor-libcbc3.1 2.10.12+ds-1 (EPL-2.0 AND LUCENT); coinor-libcgl1 0.60.9+ds-1 (EPL-2.0); coinor-libclp1 1.17.10+ds-1 (EPL-2.0 AND Expat-CMU~warranty); coinor-libcoinmp0 1.8.4+dfsg-2 (CPL-1 AND EPL-1); coinor-libcoinutils3v5 2.11.11+ds-5 (EPL-1); coinor-libosi1v5 0.108.10+ds-2 (EPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); curl 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause 等（另 1 段）); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 5 段）); dirmngr 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段）); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ 等（另 12 段）); fontconfig 2.15.0-2.3 (MIT-like?); fontconfig-config 2.15.0-2.3 (MIT-like?); fonts-dejavu-core 2.37-8 (bitstream-vera); fonts-dejavu-mono 2.37-8 (bitstream-vera); fonts-freefont-ttf 20211204+svn4273-2 (GPL-3+ AND GPL-3+ with Special Font Exception); fonts-ipafont-gothic 00303-23 (IPA-1); fonts-liberation 1:2.1.5-3 (SIL-OFL-1.1); fonts-noto-color-emoji 2.051-0+deb13u1 (Apache-2.0 AND SIL-1.1); fonts-opensymbol 4:102.12+LibO25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); fonts-tlwg-loma-otf 1:0.7.3-1 (GPL-2+ AND GPL-2+ with Font exception AND LPPL 等（另 1 段）); fonts-unifont 1:15.1.01-1 (GPL-2+); fonts-wqy-zenhei 0.9.45-8 (GPL?); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); gnupg 2.4.7-21+deb13u1 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段）); gnupg-l10n 2.4.7-21+deb13u1 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段）); gpg 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段）); gpg-agent 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段）); gpgconf 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段）); gpgsm 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ 等（另 4 段）); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); libabsl20240722 20240722.0-4 (Apache-2.0); libabw-0.1-1 0.1.3-1+b2 (MPL-2.0 AND MPL-1.1 | GPL-3 | LGPL-3); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); libarchive13t64 3.7.4-4+deb13u1 (BSD-2-clause AND Apache-2.0 AND BSD-4-clause-UCB 等（另 7 段）); libargon2-1 0~20190702+dfsg-4+b2 (CC0 or Apache-2.0); libasound2-data 1.2.14-1+deb13u1 (LGPL-2.1+); libasound2t64 1.2.14-1+deb13u1 (LGPL-2.1+); libassuan9 3.0.2-2 (LGPL-2.1+ AND LGPL-2.1 AND FSFULLR 等（另 1 段）); libatk-bridge2.0-0t64 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段）); libatk1.0-0t64 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段）); libatomic1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libatspi2.0-0t64 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ 等（另 1 段）); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libavahi-client3 0.8-16 (LGPL? AND GPL? AND BSD?); libavahi-common-data 0.8-16 (LGPL? AND GPL? AND BSD?); libavahi-common3 0.8-16 (LGPL? AND GPL? AND BSD?); libblas3 3.12.1-6 (BSD-3-clause AND BSD-3-clause-intel); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libboost-iostreams1.83.0 1.83.0-4.2 (BSL-1.0 AND Apache-2.0 AND Zlib 等（另 16 段）); libboost-locale1.83.0 1.83.0-4.2 (BSL-1.0 AND Apache-2.0 AND Zlib 等（另 16 段）); libboost-thread1.83.0 1.83.0-4.2 (BSL-1.0 AND Apache-2.0 AND Zlib 等（另 16 段）); libbox2d2 2.4.1-3+b3 (Expat AND Apache-2.0 AND Zlib); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD 等（另 9 段）); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libc6 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libcairo2 1.18.4-1+b1 (MPL? AND MIT-like?); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcdr-0.1-1 0.1.7-1+b3 (MPL-2.0); libclucene-contribs1t64 2.3.3.4+dfsg-1.2+b1 (LGPL? AND Apache-2.0?); libclucene-core1t64 2.3.3.4+dfsg-1.2+b1 (LGPL? AND Apache-2.0?); libcmis-0.6-6t64 0.6.2-2.1+b1 (MPL | GPL2+ | LGPL2+); libcmis-0.6-6t64 0.6.2-2.1+b2 (MPL | GPL2+ | LGPL2+); libcolamd3 1:7.10.1+dfsg-1 (GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 等（另 8 段）); libcom-err2 1.47.2-3+b12 (GPL-2 AND LGPL-2 AND Expat 等（另 7 段）); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libcups2t64 2.4.10-3+deb13u2 (Apache-2.0-with-GPL2-LGPL2-Exception AND Zlib AND Apache-2.0-with-GPL2-LGPL2-Exception or BSD-2-clause); libcurl3t64-gnutls 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause 等（另 1 段）); libcurl4t64 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause 等（另 1 段）); libdatrie1 0.2.13-3+b1 (LGPL-2.1+); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause 等（另 5 段）); libdbus-1-3 1.16.2-2 (GPL-2+ AND LGPL-2.1+ AND GPL-2+ or AFL-2.1, and Expat and Tcl-BSDish 等（另 3 段）); libdconf1 0.40.0-5 (LGPL-2+); libdebconfclient0 0.280 (BSD-2-Clause); libdeflate0 1.23-2 (Expat); libdrm-amdgpu1 2.4.124-2 (MIT?); libdrm-common 2.4.124-2 (MIT?); libdrm-intel1 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libe-book-0.1-1 0.1.3-2+b4 (MPL-2.0); libedit2 3.1-20250104-1 (BSD-3-clause); libelf1t64 0.192-4 (GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ 等（另 2 段）); libeot0 0.01-5+b2 (MPL-2.0 AND other); libepubgen-0.1-1 0.1.1-1+b2 (MPL-2.0); libetonyek-0.1-1 0.1.12-1 (MPL 2.0); libexpat1 2.9.0-1~deb13u1 (MIT); libexttextcat-2.0-0 3.4.7-1+b1 (BSD?); libexttextcat-data 3.4.7-1 (BSD?); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ 等（另 2 段）); libfontconfig1 2.15.0-2.3 (MIT-like?); libfontenc1 1:1.1.8-1+b2 (MIT?); libfreehand-0.1-1 0.1.2-3 (MPL-2.0 AND MPL-1.1 | GPL-3+ | LGPL-3+); libfreehand-0.1-1 0.1.2-3+b1 (MPL-2.0 AND MPL-1.1 | GPL-3+ | LGPL-3+); libfreetype6 2.13.3+dfsg-1+deb13u2 (GPL-3+ AND GPL-2+ AND FTL 等（另 10 段）); libfribidi0 1.0.16-1 (LGPL-2.1+); libgbm1 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT 等（另 8 段）); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgcrypt20 1.11.0-7+deb13u1 (GPL? AND LGPL? AND MIT? 等（另 2 段）); libgdbm6t64 1.24-2 (GPL-3+); libgfortran5 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgif7 5.2.2-1+deb13u1 (MIT AND ISC); libgl1 1.7.0-1+b2 (MIT AND Apache-2.0 AND BSD-1-clause); libgl1-mesa-dri 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT 等（另 8 段）); libglib2.0-0t64 2.84.4-3~deb13u5 (GPL-2+ AND LGPL-2.1+ AND LGPL-2+ 等（另 11 段）); libglvnd0 1.7.0-1+b2 (MIT AND Apache-2.0 AND BSD-1-clause); libglx-mesa0 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT 等（另 8 段）); libglx0 1.7.0-1+b2 (MIT AND Apache-2.0 AND BSD-1-clause); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgnutls30t64 3.8.9-3+deb13u4 (GPL? AND LGPL? AND Apache-2.0? 等（另 4 段）); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgpg-error0 1.51-4 (LGPL-2.1+ AND LGPL-2.1+ or BSD-3-clause AND g10-permissive); libgpgme11t64 1.24.2-3+deb13u1 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 2 段）); libgpgmepp6t64 1.24.2-3+deb13u1 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 2 段）); libgraphite2-3 -2+deb13u1 (LGPL-2.1+ or MPL-1.1 or GPL-2+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or MPL-1.1 等（另 1 段）); libgssapi-krb5-2 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); libharfbuzz-icu0 10.2.0-1+deb13u1 (OFL-1.1 AND MIT AND Unicode 等（另 2 段）); libharfbuzz0b 10.2.0-1+deb13u1 (OFL-1.1 AND MIT AND Unicode 等（另 2 段）); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libhunspell-1.7-0 1.7.2+really1.7.2-10+b4 (MPL?); libhyphen0 2.8.8-7+b2 (GPL-2+ or LGPL-2.1+ or MPL-1.1+); libice6 2:1.1.1-1 (MIT-like?); libicu76 76.1-4 (MIT); libidn2-0 2.3.8-2 (GPL-3+ AND LGPL-3+ or GPL-2+ AND Unicode); libjbig0 2.1-6.1+b2 (GPL-2+); libjpeg62-turbo 1:2.1.5-4 (BSD-BY-LC-NE AND Zlib AND BSD-3-clause 等（另 3 段）); libk5crypto3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); libkeyutils1 1.6.3-6 (GPL-2+ AND LGPL-2+); libkrb5-3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); libkrb5support0 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? 等（另 1 段）); libksba8 1.6.7-2+b1 (LGPL? AND GPL?); liblangtag-common 0.6.7-1 (LGPL | MPL); liblangtag1 0.6.7-1+b2 (LGPL | MPL); liblapack3 3.12.1-6 (BSD-3-clause AND BSD-3-clause-intel); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); libldap2 2.6.10+dfsg-1 (GPL-2+ AND OpenLDAP-2.8 AND OpenLDAP-2.8 and UMich and F5 等（另 13 段）); libleptonica6 1.84.1-4 (BSD?); liblerc4 4.0.0+ds-5 (Apache-2.0); libllvm19 1:19.1.7-3+b1 (APACHE-2-LLVM-EXCEPTIONS AND MIT AND BSD-3-clause 等（另 3 段）); libltdl7 2.5.4-4 (GPL-2+); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD 等（另 5 段）); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause 等（另 5 段）); libmhash2 0.9.9.9-10 (LGPL?); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libmspub-0.1-1 0.1.4-3+b5 (MPL-2.0); libmwaw-0.3-3 0.3.22-1+b2 (MPL2.0 | LGPL-2+ AND BSD); libmythes-1.2-0 2:1.2.5-1+b2 (MIT-like? AND BSD?); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libnghttp2-14 1.64.0-1.1+deb13u2 (Expat); libnghttp3-9 1.8.0-1 (MIT); libngtcp2-16 1.11.0-1+deb13u1 (MIT); libngtcp2-crypto-gnutls8 1.11.0-1+deb13u1 (MIT); libnpth0t64 1.8-3 (LGPL-2.1+); libnspr4 2:4.36-1 (MPL-2.0); libnss3 2:3.110-1+deb13u5 (MPL-2.0 AND Zlib AND BSD-3 等（另 1 段）); libnumbertext-1.0-0 1.0.11-4+b2 (LGPL-3+ or BSD-3-clause AND CC-BY-SA-3.0 or LGPL-3+ or BSD-3-clause); libnumbertext-data 1.0.11-4 (LGPL-3+ or BSD-3-clause AND CC-BY-SA-3.0 or LGPL-3+ or BSD-3-clause); libodfgen-0.1-1 0.1.8-2+b2 (MPL-2.0 | LGPL-2+); libopenjp2-7 2.5.3-2.1~deb13u2 (BSD-2 AND MIT AND BSD-3 等（另 5 段）); liborcus-0.18-0 0.19.2-6+b1 (GPL-2 or GPL-3 AND MPL-2.0 AND MIT 等（另 1 段）); liborcus-parser-0.18-0 0.19.2-6+b1 (GPL-2 or GPL-3 AND MPL-2.0 AND MIT 等（另 1 段）); libp11-kit0 0.25.5-3 (GPL-2+ with Autoconf-data exception AND BSD-3-clause AND FSFULLR 等（另 4 段）); libpagemaker-0.0-0 0.0.4-1+b2 (MPL-2.0); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpango-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段）); libpangocairo-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段）); libpangoft2-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL 等（另 3 段）); libpciaccess0 0.17-3+b3 (MIT? AND MIT-like?); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause 等（另 1 段）); libpixman-1-0 0.44.0-3 (MIT?); libpng16-16t64 1.6.48-1+deb13u6 (libpng AND expat AND GPL-2+ or BSD-like-with-advertising-clause 等（另 2 段）); libpoppler147 25.03.0-5+deb13u4 (GPL-2 or GPL-3); libproc2-0 2:4.0.4-9 (LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+); libpsl5t64 0.21.2-1.1+b1 (MIT AND Chromium); libqxp-0.0-0 0.0.2-1+b4 (MPL-2.0); libqxp-0.0-0 0.0.2-1+b5 (MPL-2.0); libraptor2-0 2.0.16-6 (GPL-3+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or Apache-2.0 等（另 1 段）); librasqal3t64 0.9.33-2.1+b2 (LGPL-2.1+ or GPL-2+ or Apache-2.0+ AND public-domain); librdf0t64 1.0.17-4+b1 (LGPL? AND Apache-2.0?); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libreoffice-base-core 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-calc-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-common 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-core-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-draw-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-impress-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-style-colibre 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-uiconfig-calc 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-uiconfig-common 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-uiconfig-draw 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-uiconfig-impress 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libreoffice-writer-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); librevenge-0.0-0 0.0.5-3+b2 (MPL-2.0 AND MPL-1.1 | GPL-3+ | LGPL-3+); librtmp1 2.4+20151223.gitfa8646d.1-2+b5 (LGPL? AND GPL?); libsasl2-2 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC 等（另 9 段）); libsasl2-modules-db 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC 等（另 9 段）); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsensors-config 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段）); libsensors5 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段）); libsepol2 3.8.1-1 (LGPL-2.1+); libsharpyuv0 1.5.0-0.1 (BSD-3-Clause); libsm6 2:1.2.6-1 (MIT-like?); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssh2-1t64 1.11.1-1+deb13u2 (BSD3 AND ISC); libssl3t64 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); libstaroffice-0.0-0 0.0.7-1+b2 (MPL2.0 | LGPL-2+ AND BSD); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libsuitesparseconfig7 1:7.10.1+dfsg-1 (GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 等（另 8 段）); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libtasn1-6 4.20.0-2+deb13u1 (LGPL? AND GPL?); libtesseract5 5.5.0-1+b1 (Apache-2.0 AND MIT); libtext-charwidth-perl 0.04-11+b4 (Artistic or GPL-1+); libtext-wrapi18n-perl 0.06-10 (Artistic or GPL-1+); libthai-data 0.1.29-2 (LGPL-2.1+); libthai0 0.1.29-2+b1 (LGPL-2.1+); libtiff6 4.7.0-3+deb13u3 (Hylafax); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libunistring5 1.3-2 (GPL-3+ AND LGPL-3+ AND LGPL-2+ 等（另 4 段）); libuno-cppu3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libuno-cppuhelpergcc3-3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libuno-purpenvhelpergcc3-3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libuno-sal3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libuno-salhelpergcc3-3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); libunwind8 1.8.1-0.1 (Expat); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libvisio-0.1-1 0.1.7-1+deb13u1 (MPL-2.0); libvulkan1 1.4.309.0-1 (Apache-2.0 AND MIT); libwayland-server0 1.23.1-3 (X11); libwebp7 1.5.0-0.1 (BSD-3-Clause); libwebpmux3 1.5.0-0.1 (BSD-3-Clause); libwpd-0.10-10 0.10.3-2+b2 (GPL? AND LGPL? AND MPL? 等（另 1 段）); libwpg-0.3-3 0.3.4-3+b2 (GPL? AND MPL? AND BSD?); libwps-0.4-4 0.4.14-2+b2 (MPL-2.0 or LGPL-2.1+); libx11-6 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-data 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-xcb1 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libxau6 1:1.0.11-1 (MIT-like?); libxaw7 2:1.0.16-1 (MIT? AND MIT-like?); libxcb-dri3-0 1.17.0-2+b1 (MIT?); libxcb-glx0 1.17.0-2+b1 (MIT?); libxcb-present0 1.17.0-2+b1 (MIT?); libxcb-randr0 1.17.0-2+b1 (MIT?); libxcb-render0 1.17.0-2+b1 (MIT?); libxcb-shm0 1.17.0-2+b1 (MIT?); libxcb-sync1 1.17.0-2+b1 (MIT?); libxcb-xfixes0 1.17.0-2+b1 (MIT?); libxcb1 1.17.0-2+b1 (MIT?); libxcomposite1 1:0.4.6-1 (MIT? AND MIT-like?); libxdamage1 1:1.1.6-1+b2 (MIT-like?); libxdmcp6 1:1.1.5-1 (MIT-like?); libxext6 2:1.3.4-1+b3 (MIT? AND MIT-like?); libxfixes3 1:6.0.0-2+b4 (MIT? AND MIT-like?); libxfont2 1:2.0.6-1+deb13u1 (MIT? AND MIT-like? AND BSD?); libxi6 2:1.8.2-1 (MIT? AND MIT-like?); libxkbcommon0 1.7.0-2 (MIT? AND MIT-like?); libxkbfile1 1:1.1.0-1+b4 (MIT-like?); libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 (MIT-1 AND ISC); libxmlsec1t64 1.2.41-1+b1 (MIT?); libxmlsec1t64-nss 1.2.41-1+b1 (MIT?); libxmu6 2:1.1.3-3+b4 (MIT? AND MIT-like?); libxpm4 1:3.5.17-1+deb13u1 (MIT?); libxrandr2 2:1.5.4-1+b3 (MIT-like?); libxrender1 1:0.9.12-1 (MIT-like?); libxshmfence1 -1 (MIT-like?); libxslt1.1 1.1.35-1.2+deb13u3 (MIT?); libxt6t64 1:1.2.1-1.2+b2 (MIT? AND MIT-like?); libxxf86vm1 1:1.1.4-1+b4 (MIT?); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyajl2 2.1.0-5+b2 (ISC); libz3-4 4.13.3-1 (Expat); libzmf-0.0-0 0.0.2-1+b9 (MPL-2.0); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); libzxcvbn0 2.5+dfsg-2+b2 (CC-BY-SA-3.0 AND Expat AND BSD-3-clause or Expat 等（另 1 段）); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mesa-libgallium 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT 等（另 8 段）); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); pinentry-curses -2 (GPL-2+ AND GPL-2 AND LGPL-3+ or GPL-2+); procps 2:4.0.4-9 (LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sensible-utils 0.0.25 (GPL-2+ AND All-permissive); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tesseract-ocr 5.5.0-1+b1 (Apache-2.0 AND MIT); tesseract-ocr-chi-sim 1:4.1.0-2 (Apache-2.0); tesseract-ocr-chi-tra 1:4.1.0-2 (Apache-2.0); tesseract-ocr-deu 1:4.1.0-2 (Apache-2.0); tesseract-ocr-eng 1:4.1.0-2 (Apache-2.0); tesseract-ocr-jpn 1:4.1.0-2 (Apache-2.0); tesseract-ocr-kor 1:4.1.0-2 (Apache-2.0); tesseract-ocr-msa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-osd 1:4.1.0-2 (Apache-2.0); tesseract-ocr-spa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-tha 1:4.1.0-2 (Apache-2.0); tesseract-ocr-vie 1:4.1.0-2 (Apache-2.0); tzdata 2026f-0+deb13u1 (public-domain); ucf 3.0052 (GPL-2); uno-libs-private 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); ure 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 等（另 9 段）); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); x11-common 1:7.7+24+deb13u1 (GPL? AND MIT?); x11-xkb-utils 7.7+9 (MIT? AND MIT-like?); xfonts-encodings 1:1.0.4-2.2 (public-domain?); xfonts-scalable 1:1.0.3-1.3 (Bitstream-font?); xfonts-utils 1:7.7+7 (MIT? AND MIT-like? AND BSD?); xkb-data 2.42-1 (MIT? AND MIT-like?); xserver-common 2:21.1.16-1.3+deb13u4 (MIT? AND MIT-like? AND BSD?); xvfb 2:21.1.16-1.3+deb13u4 (MIT? AND MIT-like? AND BSD?); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python 包（141）**

annotated-doc 0.0.4 (MIT); annotated-types 0.7.0 (MIT License); anyio 4.14.2 (MIT); APScheduler 3.11.2 (MIT); asyncpg 0.31.0 (Apache-2.0); av 18.1.0 (BSD-3-Clause); brotli 1.2.1 (MIT); certifi 2026.10.23 (MPL-2.0); cffi 2.0.0 (MIT); charset-normalizer 3.4.7 (MIT); click 8.4.1 (BSD-3-Clause); compact-json 1.8.2 (MIT); cramjam 2.14.0 (MIT); cryptography 50.0.0 (Apache-2.0 OR BSD-3-Clause); cssselect2 0.9.0 (BSD License); ctranslate2 4.8.3 (MIT); cuda-bindings 12.9.4 (LicenseRef-NVIDIA-SOFTWARE-LICENSE); cuda-pathfinder 1.6.0 (Apache-2.0); distro 1.9.0 (Apache License, Version 2.0); docstring_parser 0.18.0 (MIT); enum-tools 0.13.0 (LGPL-3.0-or-later); et_xmlfile 2.0.0 (MIT); ezdxf 1.4.5 (MIT License); fastapi 0.137.1 (MIT); fastembed 0.9.1 (Apache-2.0); faster-whisper 1.1.0 (MIT); filelock 4.2.4 (MIT); flatbuffers 25.12.19 (Apache 2.0); fonttools 4.63.0 (MIT); fsspec 2026.9.0 (BSD-3-Clause); greenlet 3.5.6 (MIT AND PSF-2.0); h11 0.16.0 (MIT); hf-xet 1.7.0 (Apache-2.0); httpcore 1.0.9 (BSD-3-Clause); httptools 0.7.1 (MIT); httpx 0.28.1 (BSD-3-Clause); huggingface_hub 1.21.0 (Apache-2.0); idna 3.16 (BSD-3-Clause); importlib_resources 7.1.0 (Apache-2.0); Jinja2 3.1.6 (BSD License); jiter 0.15.0 (MIT); kaldi-native-fbank 1.22.3 (Apache-2.0); lark-oapi 1.6.5 (MIT); loguru 0.7.3 (MIT License); lxml 6.1.1 (BSD-3-Clause); markdown-it-py 4.2.0 (MIT License); MarkupSafe 3.0.3 (BSD-3-Clause); mdurl 0.1.2 (MIT License); mmh3 5.3.1 (MIT License); mpmath (BSD); networkx 3.6.1 (BSD-3-Clause); numbers-parser 4.19.0 (MIT); numpy 2.5.4 (BSD-3-Clause AND 0BSD AND MIT 等（另 2 段）); nvidia-cublas-cu12 12.8.4.1 (NVIDIA Proprietary Software); nvidia-cuda-cupti-cu12 12.8.90 (NVIDIA Proprietary Software); nvidia-cuda-nvrtc-cu12 12.8.93 (NVIDIA Proprietary Software); nvidia-cuda-runtime-cu12 12.8.90 (NVIDIA Proprietary Software); nvidia-cudnn-cu12 9.10.2.21 (LicenseRef-NVIDIA-Proprietary); nvidia-cufft-cu12 11.3.3.83 (NVIDIA Proprietary Software); nvidia-cufile-cu12 1.13.1.3 (NVIDIA Proprietary Software); nvidia-curand-cu12 10.3.9.90 (NVIDIA Proprietary Software); nvidia-cusolver-cu12 11.7.3.90 (NVIDIA Proprietary Software); nvidia-cusparse-cu12 12.5.8.93 (NVIDIA Proprietary Software); nvidia-cusparselt-cu12 0.7.1 (NVIDIA Proprietary Software); nvidia-nccl-cu12 2.27.5 (BSD-3-Clause); nvidia-nvjitlink-cu12 12.8.93 (NVIDIA Proprietary Software); nvidia-nvshmem-cu12 3.4.5 (LicenseRef-NVIDIA-Proprietary); nvidia-nvtx-cu12 12.8.90 (Apache 2.0); olefile 0.47 (BSD-2-Clause AND HPND); onnxruntime 1.31.0 (MIT License); openpyxl 3.1.5 (MIT); packaging 26.2 (Apache-2.0 OR BSD-2-Clause); pillow 13.0.0 (MIT-CMU); pillow_heif 1.8.1 (BSD-3-Clause); playwright 1.60.0 (Apache-2.0); prometheus_client 0.26.0 (Apache-2.0 AND BSD-2-Clause); protobuf 7.36.2 (3-Clause BSD License); psycopg 3.3.4 (LGPL-3.0-only); psycopg-binary 3.3.4 (LGPL-3.0-only); py_rust_stemmers 0.1.8 (MIT); pycparser 3.0 (BSD-3-Clause); pycryptodome 3.23.0 (BSD, Public Domain); pydantic 2.13.4 (MIT); pydantic-settings 2.16.1 (MIT); pydantic_core 2.46.4 (MIT); pydyf 0.12.1 (BSD License); pyee 13.0.1 (MIT); Pygments 2.20.0 (BSD-2-Clause); pyparsing 3.3.2 (MIT); pypdf 6.21.4 (BSD-3-Clause); pypdfium2 5.14.0 (BSD-3-Clause, Apache-2.0, dependency licenses); pyphen 0.17.2 (GNU General Public License v2 or later (GPLv2+) OR GNU Lesser General Public License v2 or later (LGPLv2+) OR Mozilla Public License 1.1 (MPL 1.1)); pytesseract 0.3.13 (Apache License 2.0); python-dateutil 2.9.0.post0 (Apache-2.0 OR BSD-3-Clause); python-docx 1.2.0 (MIT); python-dotenv 1.2.2 (BSD-3-Clause); python-multipart 0.0.32 (Apache-2.0); python-pptx 1.0.2 (MIT); python-snappy 0.7.3 (BSD); PyYAML 6.0.3 (MIT); rawpy 0.27.1 (MIT); redis 7.4.0 (MIT); reportlab 4.5.1 (BSD License); requests 2.34.2 (Apache-2.0); requests-toolbelt 1.0.0 (Apache 2.0); rich 15.0.0 (MIT); safetensors 0.8.0 (Apache Software License); sentencepiece 0.2.2 (Apache-2.0); sentry-sdk 2.72.0 (MIT); setuptools 84.2.1 (MIT); shellingham 1.5.4 (ISC License); sherpa-onnx-core 2.0.1 (Apache-2.0); sherpa_onnx 2.0.1 (Apache licensed, as found in the LICENSE file); sigfig 1.4.0 (MIT); silk-python 0.2.8 (BSD); six 1.17.0 (MIT); sniffio (MIT OR Apache-2.0); starlette (BSD-3-Clause); structlog 25.5.0 (MIT OR Apache-2.0); sympy 1.14.0 (BSD); tinycss2 1.5.1 (BSD License); tinyhtml5 2.1.0 (MIT License); tokenizers 0.23.3 (Apache Software License); torch 2.10.0+cu128 (BSD-3-Clause); torch 2.10.0+cpu (BSD-3-Clause); tqdm 4.67.3 (MPL-2.0 AND MIT); triton 3.6.0 (MIT License); typer 0.25.1 (MIT); typing-inspection 0.4.2 (MIT); typing_extensions 4.15.0 (PSF-2.0); tzlocal 5.3.1 (MIT); urllib3 2.8.0 (MIT); uvicorn 0.47.0 (BSD-3-Clause); uvloop 0.22.1 (MIT License); watchfiles 1.2.0 (MIT); wcwidth 0.9.3 (MIT License); weasyprint 70.0 (BSD License); webencodings 0.5.1 (BSD); websockets 15.0.1 (BSD-3-Clause); xlsxwriter 3.2.9 (BSD-2-Clause); zopfli 0.4.1 (Apache-2.0)

**Python 轮子自带的库（83）**

alsa-lib so.2.0.0 (LGPL-2.1-or-later); alsa-lib so.2.0.0 (LGPL-2.1-or-later); Brotli · libbrotlicommon so.1.2.0 (MIT); Brotli · libbrotlidec so.1.2.0 (MIT); CTranslate2 so.4.8.3 (MIT); Cyrus SASL so.3.0.0 (BSD-Attribution-HPND-disclaimer); dav1d so.7.0.0 (BSD-2-Clause); FFmpeg libavcodec so.62.28.102 (LGPL-3.0-or-later); FFmpeg libavdevice so.62.3.102 (LGPL-2.1-or-later); FFmpeg libavfilter so.11.14.102 (LGPL-2.1-or-later); FFmpeg libavformat so.62.12.102 (LGPL-2.1-or-later); FFmpeg libavutil so.60.26.102 (LGPL-3.0-or-later); FFmpeg libswresample so.6.3.102 (LGPL-2.1-or-later); FFmpeg libswscale so.9.5.102 (LGPL-2.1-or-later); FreeType so.6.20.6 (FTL OR GPL-2.0-or-later); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC OpenMP runtime (libgomp) so.1 (GPL-3.0-or-later WITH GCC-exception-3.1); GMP so.10.5.0 (LGPL-3.0-or-later OR GPL-2.0-or-later); GnuTLS so.30.42.0 (LGPL-2.1-or-later); HarfBuzz so.0.61450.0 (MIT); JasPer so.7.0.0 (JasPer-2.0); Kerberos (com_err) so.2.1 (MIT); keyutils so.1.5 (LGPL-2.1-or-later); keyutils so.1.6 (LGPL-2.1-or-later); LAME so.0.0.0 (LGPL-2.0-or-later); libavif so.16.4.2 (BSD-2-Clause); libde265 so.0.2.3 (LGPL-3.0-or-later); libdrm so.2.4.0 (MIT); libheif so.1.23.6 (LGPL-3.0-or-later); libjpeg-turbo so.62.4.0 (IJG AND BSD-3-Clause AND Zlib); libjpeg-turbo so.8.3.2 (IJG AND BSD-3-Clause AND Zlib); libpng · libpng16 so.16.58.0 (Libpng-2.0); libselinux so.1 (public-domain); LibTIFF so.6.3.0 (libtiff); libunistring so.5.2.1 (LGPL-3.0-or-later OR GPL-2.0-or-later); libvpx so.12.0.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp · libwebpdemux so.2.0.17 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libXau so.6.0.0 (MIT); libXau so.6.0.0 (MIT); libxcb so.1.1.0 (MIT); libxcb so.1.1.0 (MIT); libxcb · libxcb-shape so.0.0.0 (MIT); libxcb · libxcb-shm so.0.0.0 (MIT); libxcb · libxcb-xfixes so.0.0.0 (MIT); libxcrypt so.1 (LGPL-2.1-or-later); libxcrypt so.1.1.0 (LGPL-2.1-or-later); Little CMS so.2.0.19 (MIT); Little CMS so.2.0.10 (MIT); MIT Kerberos so.3.3 (MIT); MIT Kerberos (GSSAPI) so.2.2 (MIT); MIT Kerberos (k5crypto) so.3.1 (MIT); MIT Kerberos (support) so.0.1 (MIT); Nettle so.8.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); Nettle (hogweed) so.6.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); oneVPL dispatcher so.2.16 (MIT); OpenBLAS · libscipy_openblas64_  (BSD-3-Clause); opencore-amr · libopencore-amrnb so.0.0.5 (Apache-2.0); opencore-amr · libopencore-amrwb so.0.0.5 (Apache-2.0); OpenJPEG so.2.5.4 (BSD-2-Clause); OpenLDAP (liblber) so.2.0.200 (OLDAP-2.8); OpenLDAP (libldap) so.2.0.200 (OLDAP-2.8); OpenSSL (libcrypto) so.3 (Apache-2.0); OpenSSL (libcrypto)  (Apache-2.0); OpenSSL (libssl) so.3 (Apache-2.0); Opus so.0.11.1 (BSD-3-Clause); PCRE so.1.2.0 (BSD-3-Clause); PCRE · libpcre2-8 so.0.7.1 (BSD-3-Clause); PostgreSQL client (libpq) so.5.18 (PostgreSQL); SVT-AV1 so.4.1.0 (BSD-3-Clause-Clear); x264 so.165 (GPL-2.0-or-later); x265 so.216 (GPL-2.0-or-later); x265 so.217 (GPL-2.0-or-later); XZ Utils (liblzma) so.5.8.4 (0BSD); Zstandard so.1.5.7 (BSD-3-Clause OR GPL-2.0-only)

**模型权重（7）**

bge-reranker-base BAAI/bge-reranker-base (MIT); firered-aed FireRedTeam/FireRedASR2-AED (Apache-2.0); glm-ocr ggml-org/GLM-OCR-GGUF (MIT); qwen3-asr-1.7b ggml-org/Qwen3-ASR-1.7B-GGUF (Apache-2.0); qwen3-vl-8b Qwen/Qwen3-VL-8B-Instruct-GGUF (Apache-2.0); qwen3.5-4b unsloth/Qwen3.5-4B-GGUF (Apache-2.0); whisper-large-v3-turbo dropbox-dash/faster-whisper-large-v3-turbo (MIT)

另有 2 个宽松许可（MIT / Apache-2.0）的 Python 客户端库未在此逐一列名，其许可全文随包保存在镜像内各自的 `*.dist-info/` 目录。

### 渲染容器（lucia-render·可选）

**自编组件（4）**

FFmpeg（自编） 9.0.2 (GPL-2.0-or-later); minizip-ng 4.2.2 (Zlib); nv-codec-headers 13.0.19.1 (MIT); OpenColorIO 2.6.0 (BSD-3-Clause)

**Debian 包（114）**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); base-files 13.8+deb13u7 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like 等（另 1 段）); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 5 段）); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ 等（另 12 段）); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); intel-media-va-driver 25.2.3+dfsg1-1 (Expat AND BSD-3-clause); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD 等（另 9 段）); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libc6 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libdav1d7 1.5.1-1 (BSD-2-clause AND public-domain AND ISC 等（另 1 段）); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause 等（另 5 段）); libdebconfclient0 0.280 (BSD-2-Clause); libdrm-common 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libexpat1 2.9.0-1~deb13u1 (MIT); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ 等（另 2 段）); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgdbm6t64 1.24-2 (GPL-3+); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libhwy1t64 1.2.0-2+b2 (Apache-2.0); libigdgmm12 22.7.2+ds1-1 (Expat AND BSD-3-clause); libimath-3-1-29t64 3.1.12-1+b3 (imath); libjxl0.11 0.11.2-0.1~deb13u3 (BSD-3-clause-Google AND ISC-License); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD 等（另 5 段）); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause 等（另 5 段）); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libmp3lame0 3.100-6+b3 (GPL-1+ AND LGPL-2+ AND LGPL-2.1+ 等（另 2 段）); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libnuma1 2.0.19-1 (LGPL? AND GPL?); libopus0 1.5.2-2 (BSD-3-clause AND BSD-2-clause); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause 等（另 1 段）); libpystring0 1.1.4-2 (BSD-Modified); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsepol2 3.8.1-1 (LGPL-2.1+); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libsoxr0 0.1.3-4+b2 (LGPL-2.1+ AND permissive1 AND permissive2 等（另 1 段）); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssl3t64 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libsvtav1enc2 2.3.0+dfsg-1 (LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause 等（另 3 段）); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libva-drm2 2.22.0-3 (Expat AND Expat-advertising AND other); libva2 2.22.0-3 (Expat AND Expat-advertising AND other); libvpl2 1:2.14.0-1+b1 (MIT); libvpx9 1.15.0-2.1+deb13u1 (BSD-3-Clause AND public-domain AND ISC); libx264-164 2:0.164.3108+git31e19f9-2+b1 (GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ 等（另 4 段）); libx265-215 4.1-2 (GPL-2+ AND LGPL-2.1+ AND Expat 等（另 1 段）); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyaml-cpp0.8 0.8.0+dfsg-7 (X11); libzimg2 3.0.5+ds1-1+b2 (WTFPL-2); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python 包（1）**

pip 25.0.1 (MIT)

### 渲染容器 AMD 显卡版（lucia-render·可选）

**自编组件（4）**

FFmpeg（自编） 9.0.2 (GPL-2.0-or-later); minizip-ng 4.2.2 (Zlib); nv-codec-headers 13.0.19.1 (MIT); OpenColorIO 2.6.0 (BSD-3-Clause)

**Debian 包（137）**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); base-files 13.8+deb13u7 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like 等（另 1 段）); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 5 段）); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ 等（另 12 段）); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); grep 3.11-4 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); intel-media-va-driver 25.2.3+dfsg1-1 (Expat AND BSD-3-clause); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD 等（另 9 段）); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libc6 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libdav1d7 1.5.1-1 (BSD-2-clause AND public-domain AND ISC 等（另 1 段）); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause 等（另 5 段）); libdebconfclient0 0.280 (BSD-2-Clause); libdrm-amdgpu1 2.4.124-2 (MIT?); libdrm-common 2.4.124-2 (MIT?); libdrm-intel1 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libedit2 3.1-20250104-1 (BSD-3-clause); libelf1t64 0.192-4 (GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ 等（另 2 段）); libexpat1 2.9.0-1~deb13u1 (MIT); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ 等（另 2 段）); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgdbm6t64 1.24-2 (GPL-3+); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libhwy1t64 1.2.0-2+b2 (Apache-2.0); libigdgmm12 22.7.2+ds1-1 (Expat AND BSD-3-clause); libimath-3-1-29t64 3.1.12-1+b3 (imath); libjxl0.11 0.11.2-0.1~deb13u3 (BSD-3-clause-Google AND ISC-License); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); libllvm19 1:19.1.7-3+b1 (APACHE-2-LLVM-EXCEPTIONS AND MIT AND BSD-3-clause 等（另 3 段）); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD 等（另 5 段）); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause 等（另 5 段）); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libmp3lame0 3.100-6+b3 (GPL-1+ AND LGPL-2+ AND LGPL-2.1+ 等（另 2 段）); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libnuma1 2.0.19-1 (LGPL? AND GPL?); libopus0 1.5.2-2 (BSD-3-clause AND BSD-2-clause); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpciaccess0 0.17-3+b3 (MIT? AND MIT-like?); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause 等（另 1 段）); libpystring0 1.1.4-2 (BSD-Modified); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsensors-config 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段）); libsensors5 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ 等（另 1 段）); libsepol2 3.8.1-1 (LGPL-2.1+); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libsoxr0 0.1.3-4+b2 (LGPL-2.1+ AND permissive1 AND permissive2 等（另 1 段）); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssl3t64 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libsvtav1enc2 2.3.0+dfsg-1 (LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause 等（另 3 段）); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libva-drm2 2.22.0-3 (Expat AND Expat-advertising AND other); libva2 2.22.0-3 (Expat AND Expat-advertising AND other); libvpl2 1:2.14.0-1+b1 (MIT); libvpx9 1.15.0-2.1+deb13u1 (BSD-3-Clause AND public-domain AND ISC); libx11-6 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-data 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-xcb1 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx264-164 2:0.164.3108+git31e19f9-2+b1 (GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ 等（另 4 段）); libx265-215 4.1-2 (GPL-2+ AND LGPL-2.1+ AND Expat 等（另 1 段）); libxau6 1:1.0.11-1 (MIT-like?); libxcb-dri3-0 1.17.0-2+b1 (MIT?); libxcb-present0 1.17.0-2+b1 (MIT?); libxcb-randr0 1.17.0-2+b1 (MIT?); libxcb-sync1 1.17.0-2+b1 (MIT?); libxcb-xfixes0 1.17.0-2+b1 (MIT?); libxcb1 1.17.0-2+b1 (MIT?); libxdmcp6 1:1.1.5-1 (MIT-like?); libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 (MIT-1 AND ISC); libxshmfence1 -1 (MIT-like?); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyaml-cpp0.8 0.8.0+dfsg-7 (X11); libz3-4 4.13.3-1 (Expat); libzimg2 3.0.5+ds1-1+b2 (WTFPL-2); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mesa-libgallium 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT 等（另 8 段）); mesa-va-drivers 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT 等（另 8 段）); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python 包（1）**

pip 25.0.1 (MIT)

### 计算环境（lucia-compute）

**自编组件（1）**

GNU LibreDWG（dwg2dxf·自编） 0.14 (GPL-3.0-or-later)

**Debian 包（88）**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); base-files 13.8+deb13u7 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like 等（另 1 段）); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ 等（另 5 段）); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ 等（另 12 段）); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause 等（另 1 段）); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD 等（另 9 段）); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libc6 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ 等（另 34 段）); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause 等（另 5 段）); libdebconfclient0 0.280 (BSD-2-Clause); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ 等（另 2 段）); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libgdbm6t64 1.24-2 (GPL-3+); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD 等（另 5 段）); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause 等（另 5 段）); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ 等（另 1 段）); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ 等（另 4 段）); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause 等（另 1 段）); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsepol2 3.8.1-1 (LGPL-2.1+); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssl3t64 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? 等（另 4 段）); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception 等（另 3 段）); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic 等（另 21 段）); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ 等（另 11 段）); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python 包（49）**

cffi 2.0.0 (MIT); charset-normalizer 3.4.7 (MIT); chinesecalendar 1.12.1 (MIT); cloudpickle 3.1.2 (BSD-3-Clause); contourpy 1.4.0 (BSD-3-Clause); cpca 0.5.5 (MIT); cryptography 50.0.0 (Apache-2.0 OR BSD-3-Clause); cycler 0.12.1 (BSD License); duckdb 1.5.6 (MIT License); et_xmlfile 2.0.0 (MIT); ezdxf 1.4.5 (MIT License); fonttools 4.63.0 (MIT); formulaic 1.2.2 (MIT); holidays 0.108 (MIT); interface_meta 2.0.1 (MIT); joblib 1.6.0 (BSD-3-Clause); kiwisolver 1.5.1 (BSD License); lxml 6.1.1 (BSD-3-Clause); matplotlib 3.11.2 (Matplotlib License (PSF-based)); narwhals 2.28.0 (MIT); networkx 3.6.1 (BSD-3-Clause); numpy 2.5.4 (BSD-3-Clause AND 0BSD AND MIT 等（另 2 段）); openpyxl 3.1.5 (MIT); packaging 26.2 (Apache-2.0 OR BSD-2-Clause); pandas 3.1.1 (BSD-3-Clause); patsy 1.0.3 (2-clause BSD); pdfminer.six 20260107 (MIT); pdfplumber 0.11.10 (MIT License); pillow 13.0.0 (MIT-CMU); pyahocorasick 2.3.1 (BSD-3-Clause and Public-Domain); pycparser 3.0 (BSD-3-Clause); pyparsing 3.3.2 (MIT); pypdf 6.21.4 (BSD-3-Clause); pypdfium2 5.14.0 (BSD-3-Clause, Apache-2.0, dependency licenses); pypinyin 0.55.0 (MIT); python-calamine 0.9.1 (MIT); python-dateutil 2.9.0.post0 (Apache-2.0 OR BSD-3-Clause); python-docx 1.2.0 (MIT); RapidFuzz 3.14.6 (MIT); rjieba 0.2.2 (MIT); scikit-learn 1.9.1 (BSD-3-Clause); scipy 1.18.1 (BSD License); six 1.17.0 (MIT); statsmodels 0.15.0 (BSD-3-Clause); threadpoolctl 3.8.0 (BSD-3-Clause); typing_extensions 4.15.0 (PSF-2.0); tzdata 2026.6 (Apache-2.0); wrapt 2.5.2 (BSD-2-Clause); xlrd 2.0.2 (BSD)

**Python 轮子自带的库（25）**

Brotli · libbrotlicommon so.1.2.0 (MIT); Brotli · libbrotlidec so.1.2.0 (MIT); FreeType so.6.20.6 (FTL OR GPL-2.0-or-later); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); HarfBuzz so.0.61450.0 (MIT); libavif so.16.4.2 (BSD-2-Clause); libjpeg-turbo so.62.4.0 (IJG AND BSD-3-Clause AND Zlib); libpng · libpng16 so.16.58.0 (Libpng-2.0); LibTIFF so.6.3.0 (libtiff); libwebp so.7.2.0 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp · libwebpdemux so.2.0.17 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libXau so.6.0.0 (MIT); libxcb so.1.1.0 (MIT); Little CMS so.2.0.19 (MIT); OpenBLAS  (BSD-3-Clause); OpenBLAS · libscipy_openblas64_  (BSD-3-Clause); OpenJPEG so.2.5.4 (BSD-2-Clause); XZ Utils (liblzma) so.5.8.4 (0BSD); Zstandard so.1.5.7 (BSD-3-Clause OR GPL-2.0-only)

**字体（2）**

DejaVu Sans  (Bitstream-Vera AND public-domain); Droid Sans Fallback  (Apache-2.0)

### 交付包附带的第三方程序

**自带程序（3）**

cloudflared 出厂时下载的最新版 (Apache-2.0); PostgreSQL 16.16 (PostgreSQL); Valkey 9.1.2 (BSD-3-Clause)

**Alpine 包（49）**

alpine-baselayout 3.7.2-r1 (GPL-2.0-only); alpine-baselayout-data 3.7.2-r1 (GPL-2.0-only); alpine-keys 2.6-r0 (MIT); alpine-release 3.24.4-r0 (MIT); apk-tools 3.0.9-r0 (GPL-2.0-only); bash 5.3.9-r1 (GPL-3.0-or-later); busybox 1.37.0-r31 (GPL-2.0-only); busybox-binsh 1.37.0-r31 (GPL-2.0-only); ca-certificates-bundle 20261020-r0 (MPL-2.0 AND MIT); gdbm 1.26-r0 (GPL-3.0-or-later); icu-data-full 78.1-r0 (ICU); icu-libs 78.1-r0 (ICU); keyutils-libs 1.6.3-r4 (GPL-2.0-or-later AND LGPL-2.0-or-later); krb5-conf 1.0-r2 (MIT); krb5-libs 1.22.3-r0 (MIT); libapk 3.0.9-r0 (GPL-2.0-only); libcap-ng 0.8.5-r2 (GPL-2.0-or-later AND LGPL-2.1-or-later); libcom_err 1.47.4-r0 (GPL-2.0-or-later AND LGPL-2.0-or-later AND BSD-3-Clause 等（另 1 段）); libcrypto3 3.5.9-r0 (Apache-2.0); libeconf 0.8.3-r0 (MIT); libedit 20260508.3.1-r1 (BSD-3-Clause); libffi 3.5.2-r1 (MIT); libgcc 15.2.0-r5 (GPL-2.0-or-later AND LGPL-2.1-or-later); libldap 2.6.15-r0 (OLDAP-2.8); libncursesw 6.6_p20260516-r0 (X11); libsasl 2.1.28-r9 (BSD-3-Clause-Attribution AND BSD-4-Clause); libssl3 3.5.9-r0 (Apache-2.0); libstdc++ 15.2.0-r5 (GPL-2.0-or-later AND LGPL-2.1-or-later); libuuid 2.42.3-r1 (BSD-3-Clause); libverto 0.3.2-r2 (MIT); libxml2 2.13.9-r2 (MIT); libxslt 1.1.43-r4 (X11); llvm21-libs 21.1.8-r1 (Apache-2.0); lz4-libs 1.10.0-r1 (BSD-2-Clause AND GPL-2.0-or-later); musl 1.2.6-r3 (MIT); musl-utils 1.2.6-r3 (MIT AND BSD-2-Clause AND GPL-2.0-or-later); ncurses-terminfo-base 6.6_p20260516-r0 (X11); nss_wrapper 1.1.12-r1 (BSD-3-Clause); openssl 3.5.8-r0 (Apache-2.0); readline 8.3.3-r1 (GPL-3.0-or-later); scanelf -r1 (GPL-2.0-only); setpriv 2.42.3-r1 (GPL-2.0-or-later); ssl_client 1.37.0-r31 (GPL-2.0-only); tini 0.19.0-r3 (MIT); tzdata 2026f-r0 (Public-Domain); xz-libs 5.8.4-r0 (GPL-2.0-or-later AND LGPL-2.1-or-later AND 0BSD 等（另 1 段）); zlib 1.4-r0 (Zlib); zstd 1.5.7-r2 (BSD-3-Clause OR GPL-2.0-or-later); zstd-libs 1.5.7-r2 (BSD-3-Clause OR GPL-2.0-or-later)

### 桌面端与网页前端

**运行时（3）**

Chromium（Electron 内置） 152.0.7977.169 (BSD-3-Clause AND LGPL-2.1-or-later); Electron 44.10.0 (MIT); Node.js（Electron 内置） 24.22.1 (MIT)

**自带程序（1）**

NSIS 安装程序  (Zlib)

**Chromium 第三方组件（有义务的部分）（32）**

AXE-CORE Accessibility Audit 152.0.7977.169 (MPL-2.0); Braille Translation Library 152.0.7977.169 (LGPL); CF 152.0.7977.169 (APSL-2.0); Checker Qual 152.0.7977.169 (GPL-2.0 WITH Classpath-exception-2.0); Darwin 152.0.7977.169 (APSL-2.0); Darwin configd 152.0.7977.169 (APSL-2.0); Eigen 152.0.7977.169 (MPL-2.0); ffmpeg 152.0.7977.169 (LGPL); glibc 152.0.7977.169 (LGPL); gtk 152.0.7977.169 (LGPL); hunspell 152.0.7977.169 (MPL-2.0); ISimpleDOM COM interfaces for accessibility 152.0.7977.169 (LGPL); libbrlapi 152.0.7977.169 (LGPL); libsecret 152.0.7977.169 (LGPL); libusbx 152.0.7977.169 (LGPL); Mozilla Personal Security Manager 152.0.7977.169 (MPL-2.0); Mozilla Windows Cert code 152.0.7977.169 (LGPL); Netscape Portable Runtime (NSPR) 152.0.7977.169 (MPL-2.0); plasma-wayland-protocols 152.0.7977.169 (LGPL); Speech Dispatcher 152.0.7977.169 (LGPL); symphonia 152.0.7977.169 (MPL-2.0); symphonia-bundle-flac 152.0.7977.169 (MPL-2.0); symphonia-bundle-mp3 152.0.7977.169 (MPL-2.0); symphonia-codec-pcm 152.0.7977.169 (MPL-2.0); symphonia-codec-vorbis 152.0.7977.169 (MPL-2.0); symphonia-common 152.0.7977.169 (MPL-2.0); symphonia-core 152.0.7977.169 (MPL-2.0); symphonia-metadata 152.0.7977.169 (MPL-2.0); url_parse 152.0.7977.169 (LGPL); v4l-utils 152.0.7977.169 (LGPL); WebKit 152.0.7977.169 (LGPL); xnu 152.0.7977.169 (APSL-2.0)

**前端依赖（npm）（86）**

@babel/runtime 7.29.7 (MIT); @dimforge/rapier3d-compat 0.12.0 (Apache-2.0); @mediapipe/tasks-vision 0.10.17 (Apache-2.0); @monogrid/gainmap-js 3.4.0 (MIT); @react-three/drei 10.7.7 (MIT); @react-three/fiber 9.6.1 (MIT); @react-three/postprocessing 3.0.4 (MIT); @tweenjs/tween.js 23.1.3 (MIT); @types/draco3d 1.4.10 (MIT); @types/offscreencanvas 2019.7.3 (MIT); @types/react 19.2.15 (MIT); @types/react-reconciler 0.28.9 (MIT); @types/stats.js 0.17.4 (MIT); @types/three 0.184.1 (MIT); @types/webxr 0.5.24 (MIT); @use-gesture/core 10.3.1 (MIT); @use-gesture/react 10.3.1 (MIT); argparse 2.0.1 (Python-2.0); base64-js 1.5.1 (MIT); bidi-js 1.0.3 (MIT); buffer 6.0.3 (MIT); builder-util-runtime 9.7.0 (MIT); camera-controls 3.1.2 (MIT); cross-env 7.0.3 (MIT); cross-spawn 7.0.6 (MIT); csstype 3.2.3 (MIT); debug 4.4.3 (MIT); detect-gpu 5.0.70 (MIT); draco3d 1.5.7 (Apache-2.0); electron-updater 6.8.11 (MIT); fflate 0.8.3 (MIT); fflate 0.6.11 (MIT); fs-extra 10.1.0 (MIT); glsl-noise 0.0.0 (MIT); graceful-fs 4.2.11 (ISC); hls.js 1.6.16 (Apache-2.0); ieee754 1.2.1 (BSD-3-Clause); immediate 3.0.6 (MIT); is-promise 2.2.2 (MIT); isexe 2.0.0 (ISC); its-fine 2.0.0 (MIT); js-yaml 4.3.2 (MIT); jsonfile 6.2.1 (MIT); lazy-val 1.0.5 (MIT); lie 3.3.0 (MIT); lodash.escaperegexp 4.1.2 (MIT); lodash.isequal 4.5.0 (MIT); maath 0.6.0 (MIT); maath 0.10.8 (MIT); meshline 3.3.1 (MIT); meshoptimizer 1.1.1 (MIT); ms 2.1.3 (MIT); n8ao 1.10.2 (ISC); path-key 3.1.1 (MIT); postprocessing 6.39.1 (Zlib); potpack 1.0.2 (ISC); promise-worker-transferable 1.0.4 (Apache-2.0); react 19.2.6 (MIT); react-dom 19.2.6 (MIT); react-use-measure 2.1.7 (MIT); require-from-string 2.0.2 (MIT); sax 1.6.0 (BlueOak-1.0.0); scheduler 0.27.0 (MIT); semver 7.7.4 (ISC); shebang-command 2.0.0 (MIT); shebang-regex 3.0.0 (MIT); stats-gl 2.4.2 (MIT); stats.js 0.17.0 (MIT); suspend-react 0.1.3 (MIT); three 0.184.0 (MIT); three 0.170.0 (MIT); three-mesh-bvh 0.8.3 (MIT); three-stdlib 2.36.1 (MIT); tiny-typed-emitter 2.1.0 (MIT); troika-three-text 0.52.4 (MIT); troika-three-utils 0.52.4 (MIT); troika-worker-utils 0.52.0 (MIT); tunnel-rat 0.1.2 (MIT); universalify 2.0.1 (MIT); use-sync-external-store 1.6.0 (MIT); utility-types 3.11.0 (MIT); webgl-constants 1.1.1 (MIT); webgl-sdf-generator 1.1.1 (MIT); which 2.0.2 (ISC); zustand 5.0.14 (MIT); zustand 4.5.7 (MIT)

**字体（4）**

@fontsource/fraunces 5.2.9 (OFL-1.1); @fontsource/hanken-grotesk 5.2.8 (OFL-1.1); @fontsource/ibm-plex-mono 5.2.7 (OFL-1.1); @fontsource/inter 5.3.0 (OFL-1.1)

**数据与素材（1）**

Noto Animated Emoji  (CC-BY-4.0)

## 四、许可证全文

常用许可证全文随交付包在 `legal/licenses/` 目录，官方地址如下：

- GNU General Public License v1：`legal/licenses/GPL-1.txt` · https://www.gnu.org/licenses/old-licenses/gpl-1.0.html
- GNU General Public License v2：`legal/licenses/GPL-2.txt` · https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
- GNU General Public License v3：`legal/licenses/GPL-3.txt` · https://www.gnu.org/licenses/gpl-3.0.html
- GNU Lesser General Public License v2.1：`legal/licenses/LGPL-2.1.txt` · https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html
- GNU Lesser General Public License v3：`legal/licenses/LGPL-3.txt` · https://www.gnu.org/licenses/lgpl-3.0.html
- Mozilla Public License 2.0：`legal/licenses/MPL-2.0.txt` · https://www.mozilla.org/MPL/2.0/
- Apache License 2.0：`legal/licenses/Apache-2.0.txt` · https://www.apache.org/licenses/LICENSE-2.0
- Artistic License (Perl)：`legal/licenses/Artistic.txt` · https://dev.perl.org/licenses/artistic.html
- Creative Commons Attribution 4.0：`legal/licenses/CC-BY-4.0.txt` · https://creativecommons.org/licenses/by/4.0/legalcode
- SIL Open Font License 1.1：`legal/licenses/OFL-1.1.txt` · https://openfontlicense.org/open-font-license-official-text/
- 桌面端：Electron 许可见安装目录 `LICENSE.electron.txt`，Chromium 及其第三方组件许可见 `LICENSES.chromium.html`（应用内「开源许可」可直接打开）。
- 渲染容器与主服务镜像：自编 FFmpeg 的许可、构建参数与完整源码在镜像内 `/opt/lucia-ffmpeg/share/lucia-render/`（见其中 SOURCE.md）。

## 五、致谢与署名

- Portions of this software are copyright © The FreeType Project (www.freetype.org). All rights reserved.
- This software is based in part on the work of the Independent JPEG Group.
- ExifTool © Phil Harvey, used under the Artistic License ("Artistic or GPL-1+", same terms as Perl), invoked as a separate process, unmodified.
- ExifTool's Geolocation.dat contains data from GeoNames (www.geonames.org), licensed under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/).
- Noto Animated Emoji © Google LLC, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/); resized to 160 × 160 px and re-encoded as WebP.
- PDFium © The PDFium Authors (BSD-3-Clause / Apache-2.0), bundled in pypdfium2.
- Droid Sans Fallback © Google Inc. (Apache-2.0); DejaVu fonts © Bitstream / DejaVu authors (Bitstream Vera License).
